from datetime import datetime
import json

import pytest

from ashare import automation as auto, daily, flow_audit, paths, sources, strategy_review
from ashare.lab import review


@pytest.fixture
def local(tmp_path,monkeypatch):
    monkeypatch.setattr(daily,'INFO',tmp_path/'info.csv')
    for name, folder in [('DATA',tmp_path),('DAILY',tmp_path/'daily'),('REPORTS',tmp_path/'reports'),
                         ('PAPER',tmp_path/'paper'),('NOTES',tmp_path/'notes.json'),('LOG',tmp_path/'run.log')]:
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


def test_year_boundary_and_local_snapshot_run_only_in_audit(local,monkeypatch):
    day='2026-12-31'
    monkeypatch.setattr(auto,'_call',lambda *args:None)
    daily._write_text('code,name',local/'picks.csv')
    with pytest.warns(RuntimeWarning,match='2027'):
        assert '本机备份' in auto._audit(day,False)
    assert not auto.local_backup.store().exists()
    with pytest.warns(RuntimeWarning,match='2027'):
        issues=auto._audit(day,True)
    assert '本机备份' not in issues and {'交易日历','D1预案'} <= set(issues)
    assert '2027 年休市公告' in (paths.REPORTS/'自动运行.md').read_text(encoding='utf8')
    with pytest.warns(RuntimeWarning,match='2027'), pytest.raises(ValueError,match='未覆盖 2027'):
        auto.run('window',datetime(2027,1,4,9,28))


def test_window_waits_for_original_task_and_never_fetches_after_open(local,monkeypatch):
    calls=[]
    monkeypatch.setattr(auto,'_call',lambda *args:calls.append(args))
    monkeypatch.setattr(auto,'_running',lambda name:True)
    for when in ('09:28','11:43','15:55','18:05'):
        auto.run('window',datetime.fromisoformat('2026-12-14 '+when))
    monkeypatch.setattr(auto,'_running',lambda name:False)
    with pytest.raises(ValueError,match='已过采集时间'):
        auto.run('window',datetime.fromisoformat('2026-12-14 09:33'))
    for when in ('2026-12-13 09:28','2026-12-14 13:00','2026-12-14 19:00'):
        auto.run('window',datetime.fromisoformat(when))
    assert calls==[]


def test_window_only_repairs_missing_artifacts(local,monkeypatch):
    day='2026-12-14'
    folder=paths.day_dir(day)
    monkeypatch.setattr(auto,'_running',lambda name:False)
    calls=[]
    def repair(module,cmd):
        calls.append(cmd)
        if cmd=='auction':
            daily._write_text('code,name,pct,close,amount\nsh600000,浦发银行,1,10,5000',folder/'auction.csv')
            daily._write_text('list,code,name,pct,amount,ratio,label,at_limit',folder/'auction_picks.csv')
            daily._write_text(f'<section id="auction" class="auction" data-day="{day}">',paths.REPORTS/'最新.html')
        elif cmd=='midday':
            daily._write_text('东财',folder/'midday_source.txt')
        elif cmd=='close':
            daily._write_text('已发布',folder/'published.txt')
            daily._write_text(json.dumps(dict(day=day)),folder/'summary.json')
            daily._write_text('trade_date,code,name,pct,close,amount\n'+day+',sh600000,浦发银行,1,10,5000',folder/'market.csv')
    monkeypatch.setattr(auto,'_call',repair)
    daily._write_text('code,name,pct,amount,net_main\nsh600000,浦发银行,1,5000,0',folder/'midday.csv')
    assert not auto.inspect_day(day)['午间']['ok']
    for when in ('09:28','09:33','11:43','12:15','15:55','18:05'):
        auto.run('window',datetime.fromisoformat(day+' '+when))
    assert calls==['auction','midday','close']
    assert auto.inspect_day(day)['午间']['ok']
    with pytest.raises(ValueError,match='A1') as early:
        auto._window(day,'18:25')
    assert 'A2' not in str(early.value)
    with pytest.raises(ValueError,match='A1.*A2'):
        auto._window(day,'18:55')
    def push(log):
        calls.append('retry')
        daily._write_text('{"online":{"result":"ok"}}',local/'status.json')
    monkeypatch.setattr(auto.online,'retry_pending',push)
    daily._write_text('{"online":{"result":"error","at":"2026-12-14 09:27"}}',local/'status.json')
    auto._window(day,'09:33')
    assert calls==['auction','midday','close','retry']


def test_minute_start_and_missing_order_stage(local):
    prior=auto.inspect_day('2026-12-11')
    assert '分钟采样与核对' not in prior
    assert not prior['A1模拟单']['ok'] and '未找到当日资料包' in prior['A1模拟单']['detail']
    day='2026-12-14'
    daily._write_text('{}',local/'paper'/'inputs'/day/'manifest.json')
    first=auto.inspect_day(day)
    assert not first['分钟采样与核对']['ok']
    assert not first['A1模拟单']['ok'] and '已封包' in first['A1模拟单']['detail']
    daily._write_text(json.dumps(dict(day=day,valid=242,expected=242,missing_slots=[])),local/'minute'/day/'check.json')
    assert auto.inspect_day(day)['分钟采样与核对']['ok']
    partial = dict(day=day, valid=482, expected=484, missing_slots=[], stocks={
        'sh600001': dict(longest_gap=2, max_delay_seconds=21), 'sz000001': dict(longest_gap=0, max_delay_seconds=7)})
    daily._write_text(json.dumps(partial),local/'minute'/day/'check.json')
    minute = auto.inspect_day(day)['分钟采样与核对']
    assert not minute['ok'] and '1 只有缺档，最长缺 2 档' in minute['detail'] and '21 秒' in minute['detail']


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


def test_source_coverage_and_calendar_gaps(local):
    day = '2026-12-11'
    folder = paths.day_dir(day)
    header = 'code,name,pct,amount,net_main,trade_date\n'
    rows = f'sh600000,浦发银行,1,5000,0,{day}\nsz000001,平安银行,2,6000,-20,{day}\nsh600001,ST甲,0,1,,{day}'
    for slot in ('market','midday'):
        daily._write_text(header + rows,folder/f'{slot}.csv')
    daily._write_text(sources.SINA_SOURCE,folder/'source.txt')
    daily._write_text('东财',folder/'midday_source.txt')
    daily._write_text(json.dumps(dict(day=day,flow_source='新浪')),folder/'summary.json')
    result = auto.inspect_day(day)
    assert '2/2' in result['资金与行情']['detail'] and result['资金与行情']['ok']
    assert not result['午后分拆']['ok'] and '异源' in result['午后分拆']['detail']
    daily._write_text(sources.SINA_SOURCE,folder/'midday_source.txt')
    report = '\n'.join(flow_audit.report(day,3))
    assert '|新浪收盘|1/5|1/20|' in report and '|午后达标|1/5|1/20|' in report
    assert '|东财收盘|0/5|0/20|' in report and '|主板合计|0/5|0/20|' in report
    assert '12-10|缺午间档' in report and '12-12' not in report
    assert not flow_audit.inspect(day,5).close.ok
    daily._write_text(header + rows.replace('6000,-20','6001,-20'),folder/'midday.csv')
    result = flow_audit.inspect(day,3)
    assert not result.split_ok and result.split == 1 and '倒退' in result.reason
    daily._write_text(header + rows.replace('6000,-20','6000,'),folder/'market.csv')
    assert not auto.inspect_day(day)['资金与行情']['ok']


def test_noon_proof_rejects_swapped_date_and_equal_length_change(local):
    folder = paths.day_dir('2026-12-11')
    file = folder/'midday.csv'
    daily._write_text('code,net_main\nsh600000,-10',file)
    daily._write_snapshot(daily._read_csv(file),file,folder/'midday_source.txt','东财')
    assert sources.saved_table(file).net_main.tolist() == [-10]
    other = paths.day_dir('2026-12-10')
    other.mkdir()
    for p in (file,file.with_suffix('.sha256')):
        (other/p.name).write_bytes(p.read_bytes())
    assert sources.saved_table(other/file.name) is None
    file.write_bytes(file.read_bytes().replace(b'-10', b'-20'))
    assert sources.saved_table(file) is None


def test_board_total_verified_against_snapshot_and_legacy_summary(local):
    day = '2026-12-11'
    folder = paths.day_dir(day)
    daily._write_text('已发布',folder/'published.txt')
    daily._write_text('东财',folder/'source.txt')
    daily._write_text('code,name,pct,amount,net_main,trade_date,close\n'
                      f'sh600000,浦发银行,1,500000000,-100000000,{day},10',folder/'market.csv')
    daily._write_text(json.dumps(dict(day=day,net_main=-1)),folder/'summary.json')
    assert '合计 -1.0 亿元' in auto._text(day,'close')
    daily._write_text(json.dumps(dict(day=day,net_main=1)),folder/'summary.json')
    assert '主板主力合计未核实' in auto._text(day,'close')
    assert not auto.inspect_day(day)['资金与行情']['ok']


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
