import json
from datetime import datetime

import pytest

from ashare import million_forward, wealth_studies


DAY, MON = '2026-12-18', '2026-12-21'
NOW = datetime.fromisoformat(MON+'T16:30:00+08:00')
A, B, C = 'sh600000', 'sz000001', 'sh600036'


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding='utf8')


def test_omissions_use_original_reason_and_exclude_broken_price_chain(tmp_path):
    stocks = {c:dict(name=c, close=10) for c in (A,B,C)}
    study = dict(ranked=[dict(code=A, reason='资金持续流入')], excluded={B:'订单未确认', C:'缺资料'})
    target = tmp_path/'daily'/MON/'market.csv'
    target.parent.mkdir(parents=True)
    target.write_text('code,preclose,close,volume,trade_date\n'+
                      f'{A},10,9,510,{MON}\n{B},10,11,700,{MON}\n{C},12,13,900,{MON}\n')
    before = wealth_studies._outcomes(tmp_path, DAY, NOW.replace(hour=14), stocks, study)
    assert before[0]['issue'] == '未到期'
    rows = wealth_studies._outcomes(tmp_path, DAY, NOW, stocks, study)
    assert [r['n'] for r in rows] == [1,3,5,10,20,60]
    assert [r['reason'] for r in rows[0]['cases']] == ['资金持续流入','订单未确认']
    assert rows[0]['unknown'] == 1 and rows[0]['missed'] == 1
    assert rows[1]['issue'] == '未到期'


def test_unverified_study_and_invalid_day_do_not_open_other_versions(tmp_path):
    at, version = DAY+'T20:15:00+08:00', 'f'*64
    write(tmp_path/'automation'/DAY/'2015-scout-local.json',dict(day=DAY,at=at,finance_version=version))
    file = tmp_path/'ai_million/studies'/DAY/(version+'.json')
    write(file,dict(model='隔离验证',status='样例入选'))
    assert '隔离研究' in wealth_studies.overview(tmp_path,NOW)['daily']['status']
    write(file,dict(model='decision',status='请求结果待核',at=at,version=version))
    assert wealth_studies.overview(tmp_path,NOW)['daily']['status']=='请求结果待核'
    write(file,dict(model='decision',status='已答',at=at,version='b'*64))
    result = wealth_studies.overview(tmp_path,NOW)
    assert result['daily'] is None and result['archive']['latest']['status']=='淘汰'
    with pytest.raises(ValueError):
        wealth_studies.overview(tmp_path,NOW,'../')


def test_study_uses_post_feed_version_once(tmp_path):
    from ashare import wealth_service
    for stamp, version in [('2015','a'*64),('2045','b'*64)]:
        at = DAY+f'T20:{stamp[2:]}:00+08:00'
        write(tmp_path/'automation'/DAY/f'{stamp}-scout-local.json',dict(day=DAY,at=at,finance_version=version))
        write(tmp_path/'ai_million/studies'/DAY/(version+'.json'),dict(model='decision',status=stamp,at=at,version=version))
    result = wealth_studies.overview(tmp_path,NOW)
    assert result['days']==[DAY] and result['daily']==dict(status='2045',version='b'*64)
    before = datetime.fromisoformat(DAY+'T20:42:00+08:00')
    assert wealth_studies.overview(tmp_path,before)['daily']==dict(status='2015',version='a'*64)
    assert wealth_service._desk_panel(tmp_path,DAY,[A],before)['version']=='a'*64
    assert wealth_service._desk_panel(tmp_path,DAY,[A],NOW)['version']=='b'*64


def test_exit_route_is_actual_fill_not_intention(tmp_path):
    quote = dict(quote_at=DAY+'T10:00:00+08:00',price_fen=1000,suspended=False,
                 bid=1000,bid_qty=1000,ask=1002,ask_qty=1000,limit_down=900,limit_up=1100)
    event = dict(code=A,day=DAY,model='decision',qty=300,sellable=300,price_fen=1000,quote=quote,
                 reduce_qty=100,replacement=dict(code=B,qty=300,price_fen=1000,quote=dict(quote,ask_qty=0)))
    frames = [dict(day=day,closes={A:900,B:1100},suspended=[],rights=[]) for day in (DAY,MON)]
    actual = million_forward._value(event,frames)
    trial = dict(event=dict(event,model='隔离验证'))
    write(tmp_path/'research/million-exits/latest.json',dict(version='exit-v1',day=MON,groups=[trial,actual]))
    group, = wealth_studies.overview(tmp_path,NOW)['exits']['groups']
    assert group['route']=='留现金' and '未成交' in group['reason']
    assert group['paths']['D']['values']==group['paths']['C']['values']
    assert group['paths']['D']['values'][0][1]>0
    assert group['paths']['D']['values'][1] is None
    assert 'quote' not in json.dumps(group)
