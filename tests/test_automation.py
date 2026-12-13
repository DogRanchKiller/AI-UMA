from datetime import datetime
import json

import pytest

from ashare import automation as auto, daily, paths, strategy_review
from ashare.lab import review


@pytest.fixture
def local(tmp_path,monkeypatch):
    for name, folder in [('DATA',tmp_path),('DAILY',tmp_path/'daily'),('REPORTS',tmp_path/'reports'),
                         ('NOTES',tmp_path/'notes.json'),('LOG',tmp_path/'run.log')]:
        monkeypatch.setattr(paths,name,folder)
    return tmp_path


def test_missed_windows_and_repeated_notes(local,monkeypatch):
    def unexpected(*args):
        pytest.fail(f'不应重复或跨日运行 {args}')
    monkeypatch.setattr(auto,'_call',unexpected)
    for job,stamp in [('morning','2026-12-14 09:16'),('noon','2026-12-14 13:00'),
                      ('audit','2026-12-13 22:00'),('close','2026-10-01 16:00')]:
        auto.run(job,datetime.fromisoformat(stamp))
    daily._write_text(json.dumps(dict(day='2026-12-14',items=[dict(slot='午休',text='原稿')])),paths.NOTES)
    auto.run('noon',datetime.fromisoformat('2026-12-14 12:30'))
    with pytest.raises(ValueError,match='缺同日快照'):
        auto.run('noon',datetime.fromisoformat('2026-12-15 12:30'))
    assert auto._read(paths.NOTES)['items'][0]['text']=='原稿'


def test_missing_day_repairs_close_first_and_does_not_backfill_intraday(local,monkeypatch):
    calls=[]
    monkeypatch.setattr(auto,'_call',lambda *args:calls.append(args))
    issues=auto._audit('2026-12-14',True)
    assert calls==[('ashare','close')]
    assert {'竞价','午间','分钟采样与核对','A2模拟单'} <= set(issues)
    assert 'A2结算' not in issues
    assert '待核' in (paths.REPORTS/'自动运行.html').read_text(encoding='utf8')


def test_notes_reject_cross_day_and_preserve_unknown_pool(local):
    day='2026-12-14'
    folder=paths.day_dir(day)
    daily._write_text('已发布',folder/'published.txt')
    daily._write_text(json.dumps(dict(day=day,zt=0,zb=None,dt=3,net_main=15,flow_source='新浪')),folder/'summary.json')
    for stamp in ('2026-12-11',day):
        daily._write_text('trade_date,code,name,pct,amount,close\n'+stamp+',sh600000,浦发银行,1,5000,10\n',folder/'market.csv')
        text=auto._text(day,'close')
        if stamp!=day:
            assert not text
        else:
            assert '涨停 0 家' in text and '炸板未取到' in text and '主力合计未核实' in text


def test_blind_rejects_cross_day_and_invalid_json_independently(local):
    day='2026-12-14'
    folder=local/'research'/'model-lab'/'blind'/day
    packets=review._packets({'a'*16:dict(date=day,horizon=3,facts={})})
    for name,role in review.ROLES.items():
        daily._write_text(json.dumps(packets[role]),folder/f'{role}.json')
        answer=dict(packets[role]['answers'][0],reviewer=name,evidence='量',risk='价',invalidate='走弱')
        if name=='Cedar':
            answer['date']='2026-12-11'
        daily._write_text('{' if name=='Maple' else json.dumps([answer]),folder/'answers'/f'{name}.json')
    assert auto._blind(day,{})=='1/3，待计入模型'
    row=review.submitted(folder/'answers'/'Birch.json')[0]
    stage=dict(checks=[dict(case_id='a'*16,horizon=3,date=day,answers=[row])])
    assert auto._blind(day,stage)=='1/3'


def test_prior_research_keeps_missing_prices_out_of_mean_and_isolates_bad_archive(local):
    day='2026-12-14'
    prior='2026-12-11'
    data=dict(day=day,dates=[prior,day],stocks={'sh600000':dict(pct=4)},feed=dict(news={}),
              candidates=[],extra=[],simulation=dict(plan=dict(rows=[])),allocation=dict(funds=[]))
    groups={name:[] for name in strategy_review.METHODS}
    groups['波段趋势']=[dict(code='sh600000'),dict(code='sz000001')]
    study=dict(autoResearch=dict(day=prior,groups=groups,source=prior),fallback=False)
    strategy_review.save(study)
    assert strategy_review.build(data)['review']['波段趋势']==dict(total=2,same=0,valid=1,mean=4)
    daily._write_text('{',local/'decision'/'research'/f'{prior}.json')
    result=strategy_review.build(data)
    assert not result['review'] and prior in result['issue'] and len(result['groups'])==8


def test_audit_recomputes_missing_lab_with_expected_day(local,monkeypatch):
    from ashare.lab import __main__ as lab
    calls=[]
    monkeypatch.setattr(auto,'inspect_day',lambda day:{'模型研究':dict(ok=bool(calls),detail='')})
    monkeypatch.setattr(auto,'_ready',lambda day:True)
    monkeypatch.setattr(auto,'_call',lambda *args:calls.append(args))
    monkeypatch.setattr(lab,'refresh',lambda *,expected_day:calls.append(expected_day))
    assert auto._audit('2026-12-14',True)==[]
    assert calls==['2026-12-14',('ashare.decision_feed','offline')]
