import json

import pytest

from ashare import paths, sources, study_chat


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    for day, price in [('2026-12-11', '9.31'), ('2026-12-14', '10.00')]:
        folder = paths.day_dir(day)
        folder.mkdir(parents=True)
        (folder/'market.csv').write_text(
            'trade_date,code,name,close,pct,volume,amount,net_main\n'
            f'{day},sh600000,浦发银行,{price},1.1,200,500000,12300\n'
            f'{day},sz000001,平安银行,11.30,-2.5,150,300000,-25000\n'
            f'{day},sh600519,贵州茅台,1500,0,30,100000,999999\n'
            f'{day},sz000002,ST样例,3.00,0,30,20000,1000\n', encoding='utf-8')
        (folder/'source.txt').write_text(sources.SINA_SOURCE, encoding='utf-8')
        (folder/'summary.json').write_text(json.dumps(dict(day=day, flow_source='新浪')), encoding='utf-8')
    return paths.day_dir('2026-12-14')


def test_public_rows_and_unverified_funds(archive):
    report = study_chat.build('2026-12-14')
    json.dumps(report, allow_nan=False)
    assert [r['code'] for r in report['rows']] == ['sh600000', 'sz000001', 'sh600519']
    first, _, last = report['rows']
    assert (first['close'], first['pct'], first['net']) == (10, 1.1, 12300)
    assert last['net'] is None
    assert first['name'] == '浦发银行' and '600000' in first['title']
    assert '2026-12-14' in first['detail'] and '新浪净额 +1.23 万元' in first['detail']
    assert '待核' in last['detail'] and report['gaps']
    (archive/'source.txt').write_text('不明来源', encoding='utf-8')
    pending = study_chat.build('2026-12-14')['rows'][0]
    assert '净额待核' in pending['detail'] and pending['net'] is None


@pytest.mark.parametrize('file', ['market.csv', 'summary.json'])
def test_mixed_or_wrong_day(archive, file):
    path = archive/file
    content = path.read_text(encoding='utf-8').replace('2026-12-14', '2026-12-11', 1)
    path.write_text(content, encoding='utf-8')
    view = study_chat.build('2026-12-14')
    assert not view['rows'] and view['gaps']


def test_pair_follow_up_and_market_calendar(archive):
    chat = study_chat.Chat('2026-12-14')
    assert '休市' in chat.ask('昨天浦发银行')['gaps'][0]
    for question in ('上一交易日000001和浦发银行', '上周五平安银行与SH600000对比'):
        view = chat.ask(question)
        assert [r['code'] for r in view['rows']] == ['sz000001', 'sh600000']
        row = chat.ask('后者资金呢？')['rows'][0]
        assert row['name'] == '浦发银行' and '2026-12-11' in row['detail']
        assert '9.31 元' in row['detail'] and '10.00 元' not in row['detail']
        assert chat.ask('前者呢')['rows'][0]['code'] == 'sz000001'
        assert '10.00 元' in chat.ask('今天后者呢')['rows'][0]['detail']


def test_correct_subject_and_date(archive):
    chat = study_chat.Chat('2026-12-14')
    chat.ask('上周五浦发银行和平安银行对比')
    view = chat.ask('说错了，改看贵州茅台')
    assert view['day'] == '2026-12-11' and [r['code'] for r in view['rows']] == ['sh600519']
    assert chat.ask('改成今天')['day'] == '2026-12-14'
    assert not chat.ask('后者呢')['rows']


def test_no_stale_fallback(archive):
    chat = study_chat.Chat('2026-12-14')
    for question in ('2026-12-15', '12月31日', '12月10日', '昨天和今天', '2月30日',
                     'sz600000', '300001', '陌生公司资金呢', '换成', '平安银行和浦发银行和陌生公司'):
        assert chat.ask('2026-12-11 600000')['rows']
        result = chat.ask(question)
        assert result['gaps'] and not result['rows'], question
        assert not chat.ask('它呢')['rows']
    chat.ask('600000和000001')
    assert not chat.ask('它的资金呢')['rows']


def test_personal_priority_correction_and_forgetting(archive, tmp_path):
    profile = tmp_path/'profile'
    chat = study_chat.Chat('2026-12-14', profile_dir=profile)
    before = study_chat.build('2026-12-14')
    chat.prefer('资金优先')
    assert '本人已确认' not in chat.ask('浦发银行')['summary']
    with pytest.raises(ValueError):
        chat.confirm('价格优先')
    chat.confirm('资金优先')
    other = study_chat.Chat('2026-12-14', profile_dir=profile)
    reply = other.ask('浦发银行')
    assert '本人已确认偏好「资金优先」' in reply['summary']
    detail = reply['rows'][0]['detail']
    assert detail.index('净额') < detail.index('收盘')
    assert other.ask('价格呢')['rows'][0] == before['rows'][0]
    assert study_chat.build('2026-12-14') == before
    assert [p.read_text(encoding='utf-8') for p in profile.iterdir()] == ['资金优先']
    chat.prefer('价格优先')
    assert not other.confirmed
    with pytest.raises(ValueError):
        chat.confirm('资金优先')
    chat.confirm('价格优先')
    assert '价格优先' in other.ask('浦发银行')['summary']
    chat.forget()
    assert not chat.ask('它呢')['rows'] and not other.confirmed
    assert not list(profile.iterdir())


def test_same_day_group_and_missing_flow(archive):
    chat = study_chat.Chat('2026-12-14')
    view = chat.ask('上周五平安银行、600000和贵州茅台资金对比')
    assert [r['code'] for r in view['rows']] == ['sz000001', 'sh600000', 'sh600519']
    assert '无法全组比较' in view['summary'] and '最高' not in view['summary']
    assert chat.ask('第三只呢')['rows'][0]['name'] == '贵州茅台'
    follow = chat.ask('它们谁涨幅最高？')
    assert follow['day'] == '2026-12-11' and '浦发银行涨跌幅最高' in follow['summary']
    assert follow['rows'][1]['close'] == 9.31
    assert not chat.ask('后者资金呢')['rows']
    view = chat.ask('平安银行和浦发银行收盘价和资金对比')
    assert '平安银行收盘价最高' in view['summary'] and '浦发银行资金净额最高' in view['summary']
    assert view['rows'][0]['net'] == -25000


@pytest.mark.parametrize('value,expected', [('0', '浦发银行资金净额最高'),
                                           ('-25000', '资金净额相同'),
                                           ('-35000', '平安银行资金净额最高（均为净流出）')])
def test_net_sign_and_ties(archive, value, expected):
    path = archive/'market.csv'
    path.write_text(path.read_text(encoding='utf-8').replace('12300', value), encoding='utf-8')
    reply = study_chat.Chat('2026-12-14').ask('600000与000001谁的资金净额更高')
    assert expected in reply['summary'] and reply['rows'][0]['net'] == int(value)


def test_115_one_confirmed_meeting_does_not_infer_other_misses(archive):
    chat = study_chat.Chat('2026-12-14')
    chat.prefer('资金优先')
    chat.confirm('资金优先')
    meeting = dict(at='2026-12-14T07:10Z', until='2026-12-14 16:00')
    for status in ('忙碌', '有空', '主动放弃'):
        with pytest.raises(ValueError):
            chat.confirm_feedback(status, **meeting)
    with pytest.raises(ValueError):
        chat.confirm_feedback('未反馈', confirmed=True, **meeting)
    assert not chat.records()
    chat.confirm_feedback('忙碌', confirmed=True, **meeting)
    before, during, after = [chat.feedback_at(f'2026-12-14 {time}') for time in ('15:09', '15:10', '16:00')]
    assert before == after and before['availability'] == '未反馈' and not before['records']
    assert during['availability'] == '忙碌' and '恢复后汇总' in during['reminder']
    assert all(s['decision'] == '未反馈' and s['trade'] == '未知' for s in (before, during, after))
    assert len(chat.records()) == 1 and chat.confirmed == '资金优先'
    assert '本人确认忙碌' in chat.ask('浦发银行', at='2026-12-14 15:11')['rows'][0]['detail']
    assert '原因未知' in chat.ask('浦发银行', at='2026-12-14 16:00')['rows'][0]['detail']
    assert not chat.ask('浦发银行', at='2026-12-14 14:59')['rows']
    assert not chat.ask('上周五浦发银行', at='2026-12-14 15:20')['rows']


def test_decline_is_limited_to_one_opportunity(archive):
    chat = study_chat.Chat('2026-12-14')
    scope = dict(code='sh600000', opportunity='p1')
    now = '2026-12-14 15:30'
    times = dict(at='2026-12-14 15:00', until='2026-12-14 16:00', confirmed=True)
    with pytest.raises(ValueError):
        chat.confirm_feedback('主动放弃', **times)
    with pytest.raises(ValueError):
        chat.confirm_feedback('有空', at=now, until=now, confirmed=True)
    chat.confirm_feedback('主动放弃', **times, **scope)
    state = chat.feedback_at(now, **scope)
    assert state['availability'] == '未反馈' and state['decision'] == '主动放弃'
    assert '仅排除本次' in state['priority'] and '不重复提醒' in state['reminder']
    assert chat.feedback_at(now, code='sh600000', opportunity='p2')['decision'] == '未反馈'
    assert chat.feedback_at(times['until'], **scope)['decision'] == '未反馈'
    chat.confirm_feedback('有空', **times)
    view = chat.ask('浦发银行与平安银行资金对比', at=now, opportunity='p1')
    first, second = view['rows']
    assert '本人确认有空' in first['detail'] and '主动放弃' in first['detail']
    assert '主动放弃' not in second['detail'] and '遵守免打扰' in second['detail']
    assert '浦发银行资金净额最高' in view['summary']


def test_feedback_correction_and_deletion_across_sessions(archive, tmp_path):
    profile = tmp_path/'private'
    chat = study_chat.Chat('2026-12-14', profile_dir=profile)
    before = study_chat.build('2026-12-14')
    now = '2026-12-14 15:05'
    args = dict(at=now, until='2026-12-14 16:00', confirmed=True)
    key = chat.confirm_feedback('忙碌', **args)
    other = study_chat.Chat('2026-12-14', profile_dir=profile)
    assert other.feedback_at(now)['availability'] == '忙碌'
    with pytest.raises(ValueError):
        other.confirm_feedback('有空', at=now, until=args['until'], correct=key)
    assert other.confirm_feedback('有空', correct=key, **args) == key
    state = chat.feedback_at(now)
    assert state['availability'] == '有空' and state['records'][0]['revision'] == 2
    assert '忙碌' not in json.dumps(chat.records(), ensure_ascii=False)
    assert study_chat.build('2026-12-14') == before
    chat.forget_feedback(key)
    assert not other.records() and not list(profile.iterdir())
    with pytest.raises(ValueError):
        other.confirm_feedback('有空', correct=key, **args)
    other.confirm_feedback('有空', **args)
    chat.forget()
    assert not other.records() and not list(profile.iterdir())


def test_115_same_opportunities_personal_queue_and_restoration():
    chat = study_chat.Chat('2026-12-17')
    items = [dict(code='sh600000', opportunity='a', holding_risk=True),
             dict(code='sh600000', opportunity='a'),
             dict(code='sh600000', opportunity='b', pending=True),
             dict(code='sz000001', opportunity='c', low_attention=True)]
    params = dict(at='2026-12-17 10:00', until='2026-12-17 11:00', confirmed=True)
    now = params['at']
    original = chat.review(items, at=now)
    assert [r['original_rank'] for r in original['queue']] == [1, 2, 3, 4]
    chat.confirm_feedback('忙碌', **params)
    busy = chat.review(items, at=now)
    assert [r['original_rank'] for r in busy['queue']] == [1, 4, 2, 3]
    assert '恢复后汇总' in busy['queue'][1]['reminder']
    chat.confirm_feedback('有空', at='2026-12-17 10:10', until='2026-12-17 10:30', confirmed=True)
    free = chat.review(items, at='2026-12-17 10:10')
    assert [r['original_rank'] for r in free['queue']] == [1, 3, 2, 4]
    assert chat.review(items, at='2026-12-17 10:30') == busy
    chat.confirm_feedback('主动放弃', **items[1], **params)
    declined = chat.review(items, at=now)
    assert [r['original_rank'] for r in declined['skipped']] == [2]
    assert [r['original_rank'] for r in declined['queue']] == [1, 4, 3]
    assert '风险复核' in declined['queue'][0]['reminder']
    assert chat.review(items, at=params['until']) == original
