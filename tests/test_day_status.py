import base64
from datetime import datetime
import gzip
import hashlib
import importlib.util
import json
import os
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

from ashare import (__main__ as cli, automation, backup, daily, day_seal, day_status, decision_feed,
                    discover, duel, duty, evening, online, paper, paths, scorecard, strategy_review,
                    trend_research, user_picks, web_decision)
from deploy import hk_probe, hk_recovery, hk_schedule, observer


DAY = '2026-12-25'


def at(hm, day=DAY):
    return datetime.fromisoformat(day+'T'+hm+'+08:00')


def write(file, value):
    file.parent.mkdir(exist_ok=True, parents=True)
    content = (value if isinstance(value,str) else json.dumps(value,ensure_ascii=False)).encode()
    file.write_bytes(content)
    if file.parent.name == 'scorecard':
        os.utime(file,(at('21:25').timestamp(),)*2)
    return hashlib.sha256(content).hexdigest()


@pytest.fixture
def home(tmp_path,monkeypatch):
    state = tmp_path/'state'
    state.mkdir()
    data = state/'data'
    for key, path in dict(HOME=state,DATA=data,DAILY=data/'daily',PAPER=data/'paper',REPORTS=state/'reports',
                          LOG=data/'run.log',BARS=data/'bars.csv.gz',NOTES=data/'notes.json').items():
        monkeypatch.setattr(paths,key,path)
    monkeypatch.setattr(daily,'INFO',data/'info.csv')
    monkeypatch.setattr(paths,'PUSH_ENABLED',False)
    for flag in ('core_only','private_jobs','formal','research_jobs'):
        (state/f'{flag}_enabled').touch()
    return data


def test_original_tables_and_cron(home,monkeypatch):
    monkeypatch.setattr(paths,'ROOT',paths.HOME)
    assert not paths.core_only()
    (paths.HOME/'core_only_enabled').unlink()
    assert duty.due(at('21:05')) == ['Birch']
    assert duty.due(at('21:25')) == []
    assert hashlib.sha256(json.dumps([duty.DAILY,duty.WEEKLY]).encode()).hexdigest() == '11b3b25ebcee35c209c69382ee6cdbaaa5e5e0b7deabac7c3155d3ae0b3e2ff3'
    assert hashlib.sha256(hk_schedule.template().encode()).hexdigest() == '564aeb8107f4e6efcaddafc65db323cdf741fb333e0a33c8052dc9021a704936'
    assert hashlib.sha256(hk_schedule.merged_cron(b'')).hexdigest() == 'ada8e444766124020e0064cd25fcb7f40bbd7b315ae88e02099a332f568750f2'


def test_only_core_jobs(home,monkeypatch):
    assert paths.core_only() and not paths.research_jobs()
    assert not duty.FORWARD and duty.due(at('21:05')) == [] and duty.due(at('21:25')) == ['scorecard']
    assert duty.command('scorecard') == ['ashare','scorecard']
    assert hk_schedule.coverage(at('09:00').date(),core=True)['counts'] == dict(
        morning=1,auction=1,window=9,capture=242,guard=244,inspect=7,midday=1,noon=2,close=2,comment=2,
        check=2,feed=2,recover=5,cold=1,A1=2,A2=2,scorecard=1,audit=1,report=1,backup=1)
    assert hk_schedule.coverage(at('09:00','2026-12-26').date(),core=True)['counts'] == {'inspect':1,'backup':1}
    cron = hk_schedule.merged_cron(hk_schedule.merged_cron(b'# other\r\n'),core=True)
    assert cron.startswith(b'# other\r\n') and len(cron.splitlines()) == 32
    assert all(b'state/core_only_enabled' in line for line in cron.splitlines()[1:])
    calls = []
    monkeypatch.setattr(automation,'_call',lambda *args:calls.append(args))
    automation.run('morning',at('09:05'))
    assert calls == [('ashare','reveal')]


def test_no_extension_work_or_unverified_settlement(home,monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return at('18:00')
    def forbidden(*args,**kw):
        pytest.fail('不应调用')
    monkeypatch.setattr(cli,'datetime',Clock)
    monkeypatch.setattr(paper,'_now',lambda:at('18:20'))
    for obj, name in [(daily,'write_factor_page'),(daily,'write_discover_page'),(paper,'settle'),(paper,'pack'),
                      (trend_research,'intraday'),(trend_research,'refresh'),(decision_feed,'_seal_scan'),
                      (automation,'_audit'),(automation,'inspect_day')]:
        monkeypatch.setattr(obj,name,forbidden)
    for name in ('close','auction','midday'):
        monkeypatch.setattr(daily,name,lambda **kw:at('18:00').date())
    for obj,name in ((backup,'sync'),(online,'retry_pending'),(user_picks,'collect'),(duel,'reveal')):
        monkeypatch.setattr(obj,name,lambda *a,**kw:None)
    assert cli.main(['close']) == 1
    assert cli.main(['paper','settle']) == cli.main(['paper','pack']) == 1
    assert cli.main(['auction']) == cli.main(['midday']) == 0
    with pytest.raises(ValueError,match='不交单'):
        evening.run('A1')
    monkeypatch.setattr(sys,'argv',['decision_feed'])
    with pytest.raises(ValueError,match='D1 不结算'):
        decision_feed.main()
    monkeypatch.setattr(decision_feed,'datetime',Clock)
    monkeypatch.setattr(day_status,'close_check',lambda d:(True,''))
    monkeypatch.setattr(discover,'build',lambda *_:dict(desk=dict(day=DAY),dates=[DAY]))
    monkeypatch.setattr(decision_feed,'refresh',lambda *a:{})
    calls = []
    def settle(data, *, update):
        assert update
        calls.append('D1')
        return dict(day=DAY,stocks={'x':{}},simulation=dict(plan=dict(day=DAY,target='2026-12-28',rows=[],sealed='21:00'),issue='',sessions=1))
    monkeypatch.setattr(decision_feed,'settle',settle)
    monkeypatch.setattr(decision_feed,'research',lambda *_:None)
    monkeypatch.setattr(web_decision,'build_from_settlement',lambda data,settled:settled)
    monkeypatch.setattr(web_decision,'page',lambda *_:'page')
    monkeypatch.setattr(web_decision,'markdown',lambda *_:'md')
    monkeypatch.setattr(daily,'write_stock_page',lambda *a:True)
    monkeypatch.setattr(strategy_review,'save',lambda *_:calls.append('review'))
    monkeypatch.setattr(daily,'refresh_local_pages',lambda *a:calls.append('local'))
    decision_feed.main()
    assert calls == ['D1','review','local']


def test_observer_retires_instead_of_recovering(home):
    now = at('23:50')
    assert set(observer.schedule(now,formal=True,core=True)) == {'01','02','03','04','05','07','18'}
    assert set(hk_recovery.inspect_day(DAY)) == {'bars','feed','d1','paper'}
    path = home/'incidents.json'
    write(path,dict(open={'model':'old','11':'old','paper':'old'},events=[]))
    events = observer.record(path,now,{'model':True,'wealth':False,'paper':False},core=True)
    assert events == ['已停用 财富早盘','已停用 模型研究']
    assert json.loads(path.read_bytes())['open'] == {'paper':'old'}


def test_d1_written_before_display_only_failure(home,monkeypatch):
    from ashare import allocation, company, decision_auto, decision_sim, evidence
    from test_decision_sim import desk, FRI, MON, A
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return at('20:55',FRI)
    monkeypatch.setattr(decision_sim,'datetime',Clock)
    source = dict(desk(FRI),bookDates=[])
    data = dict(desk=source,dates=[FRI],market={FRI:dict(lists={A:'首板'},complete=True)},price={},errors=[])
    monkeypatch.setattr(evidence,'flows',lambda day:source['flows'])
    monkeypatch.setattr(allocation,'build',lambda day:dict(funds=[]))
    monkeypatch.setattr(decision_auto,'shortlist',lambda *args:[])
    def fail(*args):
        raise ValueError('展示资料损坏')
    monkeypatch.setattr(company,'build',fail)
    with pytest.raises(ValueError,match='展示资料损坏'):
        web_decision.build(data,update=True)
    assert day_status.next_plan(FRI)[0]
    assert json.loads((home/'decision/D1/plans'/f'{MON}.json').read_bytes())['day']==FRI


@pytest.mark.parametrize('failure', ['company', 'method_study', 'refresh_insights', 'page'])
def test_feed_keeps_settlement_and_seal_on_display_error(home, monkeypatch, failure):
    from ashare import company, decision_sim, evidence, method_study
    from test_decision_sim import A, FRI, MON, TUE, desk, market

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at('20:55', MON)

    monkeypatch.setattr(paths, 'core_only', lambda: False)
    monkeypatch.setattr(decision_sim, 'datetime', Clock)
    decision_sim.report(desk(FRI), update=True, now=at('20:55', FRI))
    market(MON, 10, 10, 10)
    source = dict(desk(MON), bookDates=[MON])
    data = dict(desk=source, dates=[MON], market={MON:dict(lists={A:'首板'}, complete=True)}, price={}, errors=[])
    monkeypatch.setattr(discover, 'build', lambda _: data)
    monkeypatch.setattr(evidence, 'flows', lambda _: source['flows'])
    monkeypatch.setattr(sys, 'argv', ['decision_feed', 'settle'])
    monkeypatch.setattr(web_decision, 'refresh_insights', lambda *_: None)

    def fail(*args):
        raise ValueError('出页失败-' + failure)

    target = {'company': company, 'method_study': method_study}.get(failure, web_decision)
    monkeypatch.setattr(target, failure if target is web_decision else 'build', fail)
    with pytest.raises(ValueError, match='出页失败-' + failure):
        decision_feed.main()
    root = home/'decision/D1'
    assert json.loads((root/'book'/f'{MON}.json').read_bytes())['trades'][0]['price'] == 1000
    assert json.loads((root/'plans'/f'{TUE}.json').read_bytes())['sealed'] == at('20:55', MON).isoformat()
    assert '决策更新失败：ValueError 出页失败-' + failure in paths.LOG.read_text('utf8')


def test_d1_settles_without_page_fields_and_reuses_result(home, monkeypatch):
    from ashare import decision_sim, evidence
    from test_decision_sim import A, FRI, desk

    source = desk(FRI)
    data = dict(desk=source, dates=[FRI], market={FRI:dict(lists={A:'首板'}, complete=True)}, price={})
    monkeypatch.setattr(evidence, 'flows', lambda _: source['flows'])
    settled = decision_feed.settle(data)
    assert settled['simulation']['plan']['funds']
    assert not (home/'decision/D1').exists()
    monkeypatch.setattr(decision_sim, 'report', lambda *a, **kw: pytest.fail('出页重复结算'))
    monkeypatch.setattr(web_decision, 'refresh_insights', lambda *_: None)
    source['bookDates'] = []
    data['errors'] = []
    study = web_decision.build_from_settlement(data, settled)
    assert study['simulation'] == settled['simulation']
    assert 'company' in study and 'company' not in settled
    assert not (home/'decision/D1').exists()


@pytest.fixture
def before_audit(home):
    folder = paths.day_dir(DAY)
    write(folder/'published.txt','已发布')
    write(folder/'summary.json',dict(day=DAY))
    write(folder/'picks.csv','list,code,name,close,boards\n')
    write(folder/'source.txt','东财')
    for key in ('market','auction','midday'):
        write(folder/f'{key}.csv',f'code,name,trade_date,pct,amount,close,net_main\nsh600000,甲,{DAY},0,1000,10,20\n')
    write(folder/'midday_source.txt','东财')
    for key in ('zt','zb','dt','yzt'):
        write(folder/f'{key}.csv','code\n')
    write(paths.REPORTS/f'{DAY}.html','<script type="application/json" id="universe">{"day":"2026-12-25","lists":{}}</script>')
    write(paths.REPORTS/f'{DAY}.md','# 12月25日（周五） 主板复盘\n\n收盘记录')
    write(home/'recs'/f'{DAY}.json',dict(day=DAY,forward=True,items=[]))
    day_seal.save(at('18:00'),closing=True)
    for name,root in [('A1',home/'paper'),('A2',home/'paper-a2')]:
        pack = root/'inputs'/DAY
        files = {k:write(pack/k,v) for k,v in [('picks.csv','code,list\n'),('复盘.md','复盘'),('holdings.csv','code\n'),
                 ('state.json',dict(signal_close={},rules=dict(top_n=5,max_positions=2),positions=[],cash=20000))]}
        digest = write(pack/'manifest.json',dict(files=files))
        order = dict(signal_day=DAY,action='none',top5=[],top5_notes=[],buys=[],sells=[],stops=[])
        write(root/'orders'/f'{DAY}.json',dict(received_at=DAY+'T18:30+08:00',order=order,inputs_sha256=digest))
        write(root/'ledger.json',dict(account=dict(id=name,capital=20000),last_settled=DAY,days=[DAY],blocked=None,
              flags=[],pending=[],code_changed=False,agent=dict(equity=[20000]),verdict=dict(account=dict(n=1,equity=20000,vs_capital=0))))
    write(home/'decision/D1/plans/2026-12-28.json',dict(day=DAY,target='2026-12-28',version=2,rows=[],sealed=DAY+'T20:50+08:00'))
    write(home/'decision/D1/book'/f'{DAY}.json',dict(day=DAY,account=dict(cash=2000000,positions={}),equity=2000000,realized=0,trades=[]))
    card = dict(through=DAY,inputs=scorecard._inputs(),answers=[dict(question='选股',text='不能判断')],
                accounts={n:dict(equity=20000,max_drawdown=0,cumulative=0,filled=0,held=0,blocked=0) for n in ('A1','A2','D1')},
                comparisons=[],pairs=[],nights=[],trades=[],picks=[],issues=[],others=[],cost=.003,stress_cost=.007,
                attribution=dict(detail=[],weights=[],missed=[],D1='不适用'))
    write(home/'scorecard/scorecard.json',card)
    write(home/'scorecard/成绩单.md',scorecard._markdown(card))
    return home


@pytest.fixture
def complete(before_audit):
    day_seal.save(at('21:40'))
    return before_audit


def test_d1_missing_previous_settlement_is_not_an_empty_account(complete):
    root = complete/'decision/D1'
    page = root/'book'/f'{DAY}.json'
    current = page.read_bytes()
    page.unlink()
    # 只有未来预案的空账户可以通过；已经到期的预案必须有对应账页。
    assert day_status.books(DAY)['D1'][0]
    write(root/'plans/2026-12-14.json',dict(day='2026-12-11',target='2026-12-14',version=2,
                                         rows=[],sealed='2026-12-11T20:50+08:00'))
    state = day_status.inspect(DAY)
    assert state['status'] == '失败' and not state['checks']['结算']['ok'] and state['streak'] == 0
    assert '2026-12-14 有预案但缺账页' in state['checks']['结算']['detail']
    page.write_bytes(current)
    assert not day_status.books(DAY)['D1'][0]


def test_states_and_notifications(complete,monkeypatch):
    out = complete/'mainline'/DAY
    sent = []
    write(complete/'ai-runs'/DAY/'picks.json',dict(packet=None))
    write(complete/'automation'/DAY/'1910-comment.json',dict(code=1))
    card = json.loads((complete/'scorecard/scorecard.json').read_bytes())
    write(complete/'scorecard/scorecard.json',dict(card,inputs=scorecard._inputs()))
    day_seal.save(at('22:05'))
    monkeypatch.setattr(day_status,'_send',lambda state:sent.append(day_status.notice(state)))
    state = day_status.run('report',at('22:15'))
    assert state['missing'] == [] and state['status'] == '正常' and state['streak'] == 1
    assert state['checks']['交单']['detail'] == 'A1 主动空仓；A2 主动空仓'
    assert state['extras']['comment'] == '缺成功回执' and '缺分钟' in state['minute']
    assert '不能判断' in sent[0][2][-1][1] and '逐笔明细' not in sent[0][2][-1][1]
    raw = (out/'status.json').read_bytes()
    day_status.run('report',at('22:20'))
    (paths.day_dir(DAY)/'auction.csv').unlink()
    state = day_status.run('report',at('22:21'))
    assert state['status']=='部分缺失' and state['streak']==1 and '不能恢复' in state['checks']['竞价、午间']['repair']
    (complete/'paper/orders'/f'{DAY}.json').unlink()
    state = day_status.run('report',at('22:22'))
    assert '尚未交单' in state['checks']['交单']['detail'] and state['streak']==0
    (paths.day_dir(DAY)/'market.csv').unlink()
    state = day_status.run('report',at('22:31'))
    assert state['status']=='失败' and 'market.csv' in state['checks']['收盘原件']['detail']
    assert (out/'status.json').read_bytes()==raw and len(list(out.glob('status*.json')))==4
    assert [msg[2][0][1] for msg in sent]==['正常','部分缺失','失败']


def test_notice_seven_long_details_fit_encrypted_url(complete,monkeypatch):
    monkeypatch.setattr(sys,'path',sys.path.copy())
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace())
    monkeypatch.setitem(sys.modules,'wechat_hk',SimpleNamespace())
    prefix = runpy.run_path(importlib.util.find_spec('deploy.hk_preopen').origin)['URL']
    folder = complete/'scorecard'
    card = json.loads((folder/'scorecard.json').read_bytes())
    card['answers'] = [
        dict(question='选股是否好过同日随机',text='A1 好过（201 批），批次有重叠，区间偏窄；A2 不如（136 批）；D1 不能判断（已有 5 / 20 批）；规则名单 看不出差别（82 批）；四榜 好过（31 批）；每日精选 不如（29 批）。'),
        dict(question='同批候选加入 AI 是否好过只用规则',text='A1 不如（93 批），批次有重叠，区间偏窄；A2 不能判断（已有 13 / 20 批）。'),
        dict(question='差距来自选股、买入、卖出还是仓位',text='A1 选股与零比较：好过、买入与零比较：不如、卖出与零比较：看不出差别、仓位与零比较：好过（50 批）；A2 选股与零比较：不如、买入与零比较：好过、卖出与零比较：不如、仓位与零比较：看不出差别（66 批），批次有重叠，区间偏窄；D1 不适用。')]
    write(folder/'scorecard.json',card)
    write(folder/'成绩单.md',scorecard._markdown(card))
    keys = ['收盘原件','竞价、午间','封存','交单','结算','次日预案','成绩单']
    # 每项开头用不同的多字节字符，避免重复句子被 gzip 过度压缩。
    details = [''.join(chr(0x20000+(i*997+j*419)%40000) for j in range(600)) for i in range(7)]
    state = dict(day=DAY,status='失败',missing=keys,checks={k:dict(detail=v) for k,v in zip(keys,details)})
    report = day_status.notice(state)
    rows = report[2]
    assert rows[1][1] == '；'.join(k+'：'+v[:31]+'等' for k,v in zip(keys,details))
    assert [state['checks'][k]['detail'] for k in keys] == details
    assert rows[2][1] == 'A1 20,000.00、A2 20,000.00、D1 20,000.00'
    text = rows[3][1]
    assert all(a['question']+'？'+a['text'] in text for a in card['answers'])
    assert '## 模拟账户' not in text and text.endswith('完整成绩单留在 scorecard/成绩单.md')
    # 仅按 hk_preopen.link 计算 URL 长度，未加密：20 字节头、12 字节 IV、16 字节标签。
    data = gzip.compress(json.dumps(report,ensure_ascii=False,separators=(',',':')).encode())
    url = prefix+base64.urlsafe_b64encode(bytes(20+12)+data+bytes(16)).decode().rstrip('=')
    assert len(url) <= 2000


def test_only_research_issues_are_extras(complete):
    folder = complete/'scorecard'
    card = json.loads((folder/'scorecard.json').read_bytes())
    issues = [f'{name}：没有原件' for name in ('每日精选','三日模型','五日模型','R21','盲评','因子','首页行业','P0','回踩','策略进化')]
    issues.append('ai-runs/2026-12-25/picks.json：无法读取原件摘要')
    card['issues'] = issues
    write(folder/'scorecard.json',card)
    write(folder/'成绩单.md',scorecard._markdown(card))
    day_seal.save(at('22:05'))
    state = day_status.inspect(DAY)
    assert state['status']=='正常' and state['streak']==1 and state['checks']['成绩单']['ok']
    assert state['extras']['成绩单']==issues and state['extras']['每日精选']=='缺当日精选'
    assert json.loads((folder/'scorecard.json').read_bytes())['issues']==issues


def test_core_issues_still_break_streak_alongside_research(complete):
    folder = complete/'scorecard'
    card = json.loads((folder/'scorecard.json').read_bytes())
    core = [f'{name}：缺数' for name in ('A1','A2','D1','规则名单','四榜','主板随机','日线','停采登记','冻结规则','每日精选以外')]
    core.extend(['2026-12-25 主板随机：没有可核的同日对照','daily/2026-12-25/picks.csv：无法读取原件摘要'])
    card['issues'] = ['每日精选：没有原件',*core]
    write(folder/'scorecard.json',card)
    write(folder/'成绩单.md',scorecard._markdown(card))
    day_seal.save(at('22:05'))
    state = day_status.inspect(DAY)
    assert state['status']=='部分缺失' and state['missing']==['成绩单'] and state['streak']==0
    assert state['checks']['成绩单']['detail']=='部分来源缺失：'+'；'.join(core)
    assert state['extras']['成绩单']==['每日精选：没有原件']


@pytest.mark.parametrize('hm,expected',[('17:59',False),('18:00',True),('18:01',True),('19:15',True),('21:40',False)])
def test_close_seals_at_first_verified_time(home,monkeypatch,hm,expected):
    now = at('18:00') if hm=='18:01' else at(hm)
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return now
    monkeypatch.setattr(cli,'datetime',Clock)
    def close(**kw):
        nonlocal now
        if hm=='18:01' and now==at('18:00'):
            now = at('18:01')
        return now.date()
    monkeypatch.setattr(daily,'close',close)
    monkeypatch.setattr(day_status,'close_check',lambda day:(True,''))
    for obj,name in ((backup,'sync'),(online,'retry_pending'),(user_picks,'collect'),(duel,'reveal'),(paper,'settle')):
        monkeypatch.setattr(obj,name,lambda *a,**kw:None)
    source = paths.day_dir(DAY)/'source.txt'
    write(source,'第一次')
    assert cli.main(['close'])==0
    folder = home/'mainline'/DAY
    if not expected:
        assert not list(folder.glob('*.json'))
        return
    first = folder/(hm.replace(':','')+'.json')
    record = json.loads(first.read_bytes())
    assert record['closing'] and datetime.fromisoformat(record['sealed'])==now
    now = at('20:01')
    write(source,'第二次')
    assert cli.main(['close'])==0
    assert list(folder.glob('*.json'))==[first] and json.loads(first.read_bytes())==record


def test_recovery_seals_already_verified_close_before_audit(before_audit):
    folder = before_audit/'mainline'/DAY
    (folder/'1800.json').unlink()
    day_status.run('audit',at('19:15'))
    record = json.loads((folder/'1915.json').read_bytes())
    assert record['closing'] and record['sealed']==at('19:15').isoformat()


def test_card_exit_codes_date_and_late_report(complete,monkeypatch):
    folder = complete/'scorecard'
    card = json.loads((folder/'scorecard.json').read_bytes())
    os.utime(folder/'成绩单.md',(at('21:25','2026-12-24').timestamp(),)*2)
    assert '非当日生成' in day_status.card_check(DAY)[1]
    card['through'] = '2026-12-24'
    write(folder/'scorecard.json',card)
    write(folder/'成绩单.md',scorecard._markdown(card))
    monkeypatch.setattr(scorecard,'run',lambda:1)
    state = day_status.run('audit',at('21:41'))
    assert '2026-12-24' in state['checks']['成绩单']['detail']
    assert day_status.notice(state)[1] == '2026-12-24'
    assert json.loads((complete/'mainline'/DAY/'repairs.json').read_bytes())['scorecard'] == 1
    card.update(through=DAY,issues=['日线：缺数'])
    write(folder/'scorecard.json',card)
    write(folder/'成绩单.md',scorecard._markdown(card))
    day_seal.save(at('22:05'))
    assert day_status.inspect(DAY)['status'] == '部分缺失'
    state = day_status.run('report',at('22:20'))
    assert state['status']=='失败' and state['missing']==['成绩单','日终时限']
    assert day_status.run('report',at('22:31'))['status']=='部分缺失'


def test_million_streak_requires_consecutive_verified_days(complete):
    checks = {k:{'ok':True} for k in ('收盘原件','封存','结算','成绩单','百万模拟')}
    previous = complete/'mainline/2026-12-25/status.json'
    write(previous,dict(streak=4))
    assert day_status._streak('2026-12-28',checks) == 1
    write(previous,dict(streak=4,checks=checks))
    assert day_status._streak('2026-12-28',checks) == 5
    checks['百万模拟']['ok'] = False
    assert day_status._streak('2026-12-28',checks) == 0


def test_minimal_streak_restarts_after_million_handover_back(complete):
    checks = {k:{'ok':True} for k in ('收盘原件','封存','结算','成绩单')}
    previous = complete/'mainline/2026-12-25'
    write(previous/'status.json',dict(streak=4,checks=checks))
    write(previous/'status-2230.json',dict(streak=5,checks={**checks,'百万模拟':{'ok':True}}))
    assert day_status._streak('2026-12-28',checks) == 1


def test_calendar_and_balances(complete):
    root = complete/'mainline'
    write(root/'2026-12-24/status.json',dict(streak=3))
    assert day_status.run('report',at('22:15'))['streak'] == 4
    assert day_status.run('report',at('22:15','2026-12-26')) is None
    assert not (root/'2026-12-26').exists()
    checks = {k:{'ok':True} for k in ('收盘原件','封存','结算','成绩单')}
    assert day_status._streak('2026-12-28',checks) == 5
    write(paths.HOME.parent/'handover.json',dict(paused_sessions=['2026-12-28']))
    assert day_status.run('report',at('22:15','2026-12-28')) is None
    assert day_status._streak('2026-12-29',checks) == 5
    (paths.day_dir(DAY)/'published.txt').unlink()
    assert day_status.run('report',at('22:20'))['streak'] == 0
    assert day_status._streak('2026-12-29',checks) == 1
    write(paths.day_dir(DAY)/'published.txt','已发布')
    write(complete/'decision/D1/book'/f'{DAY}.json',dict(day=DAY,equity=2010000,realized=0,account=dict(cash=2000000,positions={})))
    state = day_status.run('report',at('22:31'))
    assert state['status']=='失败' and '结算' in state['missing']


def test_repair_continues_after_source_failure(before_audit,monkeypatch):
    market = paths.day_dir(DAY)/'market.csv'
    raw = market.read_bytes()
    market.unlink()
    steps = []
    def fail(*args):
        steps.append(args)
        raise OSError('数据源失败')
    monkeypatch.setattr(automation,'_call',fail)
    monkeypatch.setattr(scorecard,'run',lambda:steps.append('scorecard') or 1)
    automation.run('audit',at('21:40'))
    assert steps == [('ashare','close'),'scorecard']
    out = before_audit/'mainline'/DAY
    assert json.loads((out/'repairs.json').read_bytes()) == dict(close='OSError',scorecard=1,seal='完成')
    first = (out/'2140.json').read_bytes()
    assert day_status.run('report',at('22:15'))['status']=='失败'
    market.write_bytes(raw)
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace(flock=lambda *a:None,LOCK_EX=2,LOCK_NB=1))
    monkeypatch.setattr(hk_recovery,'datetime',SimpleNamespace(now=lambda tz:at('22:20')))
    hk_recovery.run(at('22:20'))
    assert day_status._latest(out)['status']=='正常'
    assert first==(out/'2140.json').read_bytes() and (out/'2220.json').is_file()
    assert steps == [('ashare','close'),'scorecard']


def test_daily_notice_uses_existing_receipt(complete):
    for flag in ('notify','formal','private_jobs'):
        (paths.HOME/f'{flag}_enabled').touch()
    (paths.HOME/'reader.bin').write_bytes(b'fixture')
    deliveries = []
    def send(receipt,key,text,url,allowed):
        assert allowed(at('22:15')) and not allowed(at('21:40'))
        deliveries.append((key,text,url))
        receipt.touch()
    pre = SimpleNamespace(STATE=paths.HOME,WX=paths.HOME,ROOT=paths.HOME,recorded=lambda p:p.exists(),
                          link=lambda report,_:'fixture-url',deliver_notice=send)
    report = day_status.notice(day_status.inspect(DAY))
    for hm in ('22:15','22:31'):
        observer.send_day(pre,at(hm),report)
    assert deliveries==[('mainline-20261225-ok','主线正常·2026-12-25成绩单','fixture-url')]


@pytest.fixture
def private_repo(home, tmp_path, monkeypatch):
    remote = tmp_path/'private.git'
    monkeypatch.setenv('GIT_ALLOW_PROTOCOL','file')
    for role in ('AUTHOR','COMMITTER'):
        monkeypatch.setenv(f'GIT_{role}_NAME','test')
        monkeypatch.setenv(f'GIT_{role}_EMAIL','test@example.com')
    subprocess.run(['git','init','-q','--bare','-b','main',str(remote)],cwd=tmp_path,check=True)
    monkeypatch.setattr(backup,'REMOTE',str(remote))
    (paths.HOME/'backup_enabled').touch()
    home.mkdir(exist_ok=True)
    (home/'backup_enabled').touch()
    return remote


def test_mainline_backup_allowlist_and_daily_retry(home,private_repo):
    repo = home/'backup'
    prefix = f'mainline/{DAY}/'
    wanted = {prefix+f for f in ('1801.json','2140.json','status.json','status-222000000000.json')}
    wanted.update(('scorecard/scorecard.json','scorecard/成绩单.md'))
    excluded = {prefix+f for f in ('audit.json','repairs.json','2460.json','12ab.json','status-222000.json',
                'status-22200000000x.json','status.json.tmp','nested/2140.json','site_key.json')}
    excluded.update(('mainline/objects/'+'a'*64,'mainline/objects/2140.json','mainline/other/status.json',
                     'mainline/abcd-12-25/2140.json','scorecard/extra.md','scorecard/reader.bin'))
    for name in wanted | excluded:
        write(home/name,'原件 '+name+'\r\n第二行\r\n')
    for name in ('market.csv','picks.csv','summary.json'):
        write(paths.day_dir(DAY)/name,'daily\r\n')
    switch = paths.HOME/'core_only_enabled'
    switch.unlink()
    backup.sync_mainline(pytest.fail)
    assert not repo.exists()
    backup.sync(print,DAY)
    daily_files = {f'daily/{DAY}/{name}' for name in ('market.csv','picks.csv','summary.json')}
    assert set(subprocess.check_output(['git','ls-tree','-r','--name-only','main'],cwd=private_repo).decode().splitlines())==daily_files
    switch.touch()
    subprocess.run(['git','config','core.autocrlf','true'],cwd=repo,check=True)
    lock = repo/'.git/index.lock'
    lock.touch()
    errors = []
    backup.sync_mainline(errors.append)
    assert len(errors)==1 and '备份失败' in errors[0]
    lock.unlink()
    backup.sync(print,DAY)
    files = subprocess.check_output(['git','ls-tree','-rz','--name-only','main'],cwd=private_repo)
    assert set(files.decode().rstrip('\0').split('\0'))==daily_files|wanted
    for name in wanted:
        assert subprocess.check_output(['git','show','main:'+name],cwd=private_repo)==(home/name).read_bytes()
    receipt = json.loads((home/'backup-receipts'/f'{DAY}.json').read_bytes())
    assert set(receipt['files'])==daily_files and backup.check_receipt(DAY)[0]


def test_report_retries_unpushed_commit_without_rewriting_receipt(complete,private_repo,monkeypatch):
    repo = complete/'backup'
    status = complete/'mainline'/DAY/'status.json'
    proof = complete/'backup-receipts'/f'{DAY}.json'
    write(proof,dict(day=DAY,at='2026-12-25T18:03:00+08:00'))
    original = proof.read_bytes()
    card = complete/'scorecard/scorecard.json'
    write(card,dict(json.loads(card.read_bytes()),inputs=scorecard._inputs()))
    day_seal.save(at('22:05'))
    events = []
    def sent(state):
        assert json.loads(status.read_bytes())==state
        events.append('通知')
    monkeypatch.setattr(day_status,'_send',sent)
    push = online._push
    def observed_push(*args,**kwargs):
        events.append('推送')
        return push(*args,**kwargs)
    monkeypatch.setattr(online,'_push',observed_push)
    offline = private_repo.rename(private_repo.with_suffix('.offline'))
    state = day_status.run('report',at('22:15'))
    assert state['status']=='正常' and state['streak']==1 and events==['通知','推送']
    assert '主线凭据备份失败' in paths.LOG.read_text(encoding='utf8')
    commit = subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo)
    pending = repo/'.git/ashare-daily-pending'
    pending.write_bytes(b'2026-12-24')
    offline.rename(private_repo)
    assert day_status.run('report',at('22:20'))==state
    assert subprocess.check_output(['git','rev-parse','main'],cwd=private_repo)==commit
    expected = {f'mainline/{DAY}/{name}.json' for name in ('1800','2140','2205','status')}
    expected.update(('scorecard/scorecard.json','scorecard/成绩单.md'))
    files = subprocess.check_output(['git','ls-tree','-rz','--name-only','main'],cwd=private_repo)
    assert set(files.decode().rstrip('\0').split('\0'))==expected
    for name in expected:
        assert subprocess.check_output(['git','show','main:'+name],cwd=private_repo)==(complete/name).read_bytes()
    assert day_status.run('report',at('22:31'))==state
    assert events==['通知','推送','推送'] and proof.read_bytes()==original
    assert pending.read_bytes()==b'2026-12-24' and list(status.parent.glob('status*.json'))==[status]


@pytest.mark.parametrize('flag',['backup_enabled','data/backup_enabled'])
def test_report_backup_requires_both_flags(complete,monkeypatch,flag):
    for name in ('backup_enabled','data/backup_enabled'):
        if name!=flag:
            (paths.HOME/name).touch()
    monkeypatch.setattr(online,'_git',lambda *a,**kw:pytest.fail('备份未启用'))
    assert day_status.run('report',at('22:15'))['status']=='正常'
    assert not (complete/'backup').exists()
