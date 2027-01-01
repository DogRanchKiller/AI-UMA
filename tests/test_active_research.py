import json
from datetime import datetime

import pytest

from ashare import active_research as active, finance_packet, million_jobs, paths


DAY = '2026-12-25'
NOW = datetime.fromisoformat(DAY+'T20:15:00+08:00')
A, B = 'sh600000', 'sz000837'


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    root = tmp_path/'ai_million'
    root.mkdir()
    book = dict(cash=100000000, positions={}, pending=[], days=[dict(day=DAY,equity=100000000)], trades=[])
    (root/'account.json').write_text(json.dumps(book))
    q = dict(name='公开股票', close=10, pct=0, volume=1200, collected_at=NOW.isoformat(), quote_source='腾讯',
             available_at=DAY+'T15:00:10+08:00', industry='过期行业', current_industry=False, net=98765432,
             origin='旧名单', research_themes=['未核方向'])
    scan = dict(universe={A:q, B:q.copy()}, day=DAY, flow_source='东财', gaps=[], at=NOW.isoformat(),
                research=dict(candidates=[dict(code=A, themes=[], evidence={})]))
    return finance_packet.bind(scan, NOW)


def pick(code):
    return dict(code=code, reason='观察收盘价', against='缺资金', low=990, high=1010,
                invalidation='放量跌破区间', refs=['profile','quote'])


@pytest.mark.parametrize('scenario', ['缺答','分歧','重叠','否决'])
def test_joint_same_public_packet(sample, scenario):
    from ashare import joint_research
    requests = []
    def respond(name, prompt, data, receipt):
        requests.append(data)
        if name=='Birch' and scenario=='缺答':
            raise OSError('超时')
        low = 990 if name=='Cedar' else 1011 if scenario=='分歧' else 995
        answer = dict(reason='有价格',ranked=[dict(pick(B),low=low,high=low+20)],excluded={A:'缺资金'})
        if name=='Maple':
            answer['checks'] = {code:dict(verdict='否决' if scenario=='否决' else '保留观察',
                        against='资金尚未更新', invalidation='跌破前低', refs=['quote']) for code in (A,B)}
        return answer

    def review(prompt, data):
        panel, answer = joint_research.consult(data, {}, lambda:None, respond)
        assert not panel['verified'] and len(requests)==3 and all(x==data for x in requests)
        assert set(data)=={'day','stage','cutoff','version','stocks'}
        if scenario=='缺答':
            assert panel['status']=='缺答降级' and list(panel['decisions'][B]['opinions'])==['Cedar','Maple']
        return answer
    study = active.discover(sample,finance_packet.read(sample,NOW),review)
    if scenario=='重叠':
        assert [(r['code'],r['low'],r['high']) for r in study['ranked']]==[(B,995,1010)]
    else:
        assert not study['ranked'] and B in study['excluded']


def test_open_nomination_and_account_scope(sample):
    calls = []
    def ask(prompt, packet):
        calls.append(packet)
        if packet.get('stage') == '深研':
            assert set(packet['stocks']) == {A,B} and 'cash' not in packet and 'positions' not in packet
            assert not any(k in str(packet) for k in ('旧名单','过期行业','98765432','未核方向'))
            return dict(reason='有可比价格', ranked=[pick(B)], excluded={A:'缺乏经营支持'})
        assert list(packet['stocks']) == [B] and packet['research'][0]['refs'] == ['quote']
        assert packet['stocks'][B]['net'] is None and packet['stocks'][B]['industry'] is None
        return dict(reason='次日复核', plans=[dict(pick(B), action='买入', period='短期', qty=100,
                    check='10:30',stop=900, objective=1200, until='11:00')])
    result = million_jobs.research(sample, NOW, ask)
    assert result['reports'][0]['code'] == B and result['ranking']['choices'][0]['code'] == B
    saved = json.loads(next((paths.DATA/'ai_million/studies').rglob('*.json')).read_bytes())['study']
    assert saved['screen'] == dict(chosen=[A], added=[B], removed={A:'缺乏经营支持'}, moved={})
    assert saved['rule'] is None and len(calls) == 2
    assert million_jobs.research(sample, NOW, lambda *_:pytest.fail('不得重复请求')) == result


@pytest.mark.parametrize('empty', ['无合适机会','缺资料'])
def test_empty_requires_explicit_classification(sample, empty):
    result = million_jobs.research(sample, NOW, lambda *_:dict(reason='等待', ranked=[], empty=empty,
                                    excluded={A:'盈利待核',B:'估值待核'}))
    assert result['status'] == empty and result['ranking']['status'] == empty
    assert not result['reports'] and result['model'] == '隔离验证'


def test_no_prices_or_conflict_never_calls_model(sample):
    sample['universe'][A]['conflict'] = True
    sample['universe'][B].pop('collected_at')
    scan = finance_packet.bind(sample, NOW)
    result = million_jobs.research(scan, NOW, lambda *_:pytest.fail('没有可见行情'))
    assert result['status'] == '缺资料' and result['coverage']['submitted'] == 0
    assert result['ranking']['excluded'] == {A:'行情冲突待核', B:'缺可见收盘参考价'}


@pytest.mark.parametrize('bad', [dict(refs=['profile']),dict(refs=['flow']),dict(low=1100),dict(code='sh600001')])
def test_reject_invalid_decision_and_preserve_failure(sample, bad):
    with pytest.raises(ValueError, match='引用'):
        million_jobs.research(sample, NOW, lambda *_:dict(reason='样例',ranked=[dict(pick(B),**bad)],excluded={A:'待核'}))
    saved = json.loads(next((paths.DATA/'ai_million/studies').rglob('*.json')).read_bytes())
    assert saved['status']=='研究失败' and not list((paths.DATA/'ai_million/research').glob('*.json'))


def test_evidence_ties_bounded_and_resumed(sample):
    sample['universe'] = {f'sh60{i:04}':sample['universe'][A] for i in range(1237)}
    scan = finance_packet.bind(sample, NOW)
    submitted, reviews = [], []
    def ask(prompt, packet):
        if packet['stage']=='发现':
            assert len(packet['rows']) <= 192
            submitted.extend(r[0] for r in packet['rows'])
            return dict(reason='同类中保留一只', codes=[packet['rows'][-1][0]])
        reviews.append(packet['digest'] if 'digest' in packet else packet['version'])
        if len(reviews)==1:
            raise ValueError('明确失败')
        return dict(reason='无显著差异', ranked=[], empty='无合适机会', excluded=dict.fromkeys(packet['stocks'],'等待'))
    with pytest.raises(ValueError, match='明确失败'):
        million_jobs.research(scan, NOW, ask)
    result = million_jobs.research(scan, NOW, ask)
    assert submitted==sorted(scan['universe']) and len(reviews)==2 and reviews[0]==reviews[1]
    assert len(result['ranking']['excluded']) == 1237


@pytest.fixture
def formal(sample, monkeypatch):
    from ashare import ai_relay, joint_research, review_receipts
    now = NOW.replace(minute=49)
    class Clock(datetime):
        @classmethod
        def now(cls,tz):
            return now.astimezone(tz)
    for module in (million_jobs,joint_research):
        monkeypatch.setattr(module, 'datetime', Clock)
    options = dict(nominate=False)
    def answer(name, prompt, packet, *, receipt):
        tag = name+packet['stage']
        model = review_receipts.RESEARCH_MODELS[name]
        receipt.update(scope='decision',reviewer=name,model=model,reasoning_effort='high',
                       trace=dict(request_sha256='request-'+tag,response_sha256='response-'+tag))
        review_receipts.record_response(receipt,dict(id=tag,context_id=tag+'-context',model=model,
                actual_model=model,model_version='fixture',usage=dict(cost_fen=1)))
        if packet['stage']=='发现':
            return dict(codes=[B],reason='不应传入深研的初研结论')
        assert '不应传入' not in str(packet) and not {'cash','positions','answers','ranked'} & packet.keys()
        assert set(packet['stocks'])=={B}
        if name=='Cedar':
            for field in options.get('missing',[]):
                receipt.pop(field)
            if 'reuse' in options:
                from hashlib import sha256
                key = options['reuse']
                raw = 'Cedar发现'+('-context' if key=='context_id' else '')
                receipt[key] = sha256(raw.encode()).hexdigest()
        result = dict(reason='等待',ranked=[],excluded={B:'暂不参与'},empty='无合适机会')
        if options['nominate']:
            result = dict(reason='复核',ranked=[options.get('pick',pick(B))],excluded={})
        if name=='Maple':
            result['checks'] = {B:dict(verdict='保留观察',against='缺证',invalidation='失效',refs=['quote'])}
        return result
    monkeypatch.setattr(ai_relay,'ask_decision',answer)
    monkeypatch.setattr(ai_relay,'settings',lambda:pytest.fail('不应进入账户规划'))
    sample['universe'].update({f'sh6010{i:02}':sample['universe'][A] for i in range(11)})
    scan = finance_packet.bind(dict(sample,at=now.isoformat()),now)
    path = paths.DATA/'automation'/DAY/'2045-scout-local.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(scan))
    return scan,now,options,paths.DATA/'ai_million/studies'/DAY/(scan['finance_version']+'.json')


@pytest.mark.parametrize('key',['context_id','response_id'])
def test_screen_reuse_before_seal(formal,key):
    scan,now,options,path = formal
    options['reuse'] = key
    record = million_jobs.research(scan,now)
    saved = json.loads(path.read_bytes())
    q = saved['study']['qualification']
    assert record['status']=='缺资料' and not saved['panel']['verified'] and not q['verified']
    assert q['levels'][A]=='L1' and q['levels'][B]=='L2' and '复用' in str(q['issues'])


@pytest.mark.parametrize('key',['context_id','response_id'])
def test_readback_rechecks_discovery_ids(formal,key):
    from ashare import close_proof
    scan,now,_,path = formal
    record = million_jobs.research(scan,now)
    assert record['status']=='主动空仓' and not close_proof.audit(paths.DATA,record)
    saved = json.loads(path.read_bytes())
    calls = saved['attempts'][0]
    calls[0][key] = calls[1]['members']['Maple'][key]
    path.write_text(json.dumps(saved))
    assert close_proof.audit(paths.DATA,record)
    plan = next((paths.DATA/'ai_million/research').glob('*.json'))
    original = plan.read_bytes()
    assert million_jobs.research(scan,now)['status']=='缺资料' and plan.read_bytes()==original


@pytest.mark.parametrize('key',['context_id','response_id'])
def test_two_discovery_batches_must_have_distinct_receipts(formal,key):
    from ashare import close_proof, review_receipts
    scan,now,_,path = formal
    plan = million_jobs.research(scan,now)
    saved = json.loads(path.read_bytes())
    first,deep = saved['attempts'][0]
    second = dict(first,context_id='another',response_id='another',request='another',codes=[A])
    screens = [first,second]
    assert not review_receipts.research_issues(deep['members'],saved['panel']['digest'],screens)
    second[key] = first[key]
    assert any('初研批次' in x for x in review_receipts.research_issues(deep['members'],saved['panel']['digest'],screens))
    saved['attempts'][0].insert(1,second)
    assert not close_proof.verified_study(saved,scan,plan['packet']['decision'])


def test_active_empty_requires_original_finance_packet(formal):
    from ashare import close_proof
    scan,now,_,path = formal
    plan = million_jobs.research(scan,now)
    assert plan['status']=='主动空仓' and not close_proof.audit(paths.DATA,plan)
    (paths.DATA/'finance-packets'/DAY/path.name).write_bytes(b'{}')
    assert close_proof.audit(paths.DATA,plan)
    assert million_jobs.research(scan,now)['status']=='缺资料'


def test_timely_empty_product_does_not_clear_missing_original(formal,monkeypatch):
    from ashare import day_health
    from deploy import hk_probe
    scan,now,_,path = formal
    state = paths.DATA/'state'
    state.mkdir()
    monkeypatch.setattr(paths,'HOME',state)
    for name in ('core_only','private_jobs','formal','independent','unified','million_writer'):
        (state/f'{name}_enabled').touch()
    plan = million_jobs.research(scan,now)
    assert plan['status']=='主动空仓'
    due = now.replace(minute=45)
    slots = {'29':due.isoformat()}
    def inspect():
        records = hk_probe.collect(slots,paths.DATA,None,None)
        assert records['29'][1] == plan['finished_at']
        return day_health.inspect(now.replace(hour=23,minute=50),slots,records,{'29':True})
    first = inspect()
    assert first['business']['次日独立审核']['ok'] and '百万模拟' in first['missing']
    path.unlink()
    second = inspect()
    assert second['products']['29']['ok'] and '次日独立审核' in second['missing']
    assert '原始回执' in second['business']['次日独立审核']['detail']


@pytest.mark.parametrize('missing',['cost_fen','actual_model','version','context_id'])
def test_unverified_nomination_stays_observation(formal,missing):
    scan,now,options,path = formal
    options.update(nominate=True,missing=[missing])
    record = million_jobs.research(scan,now)
    study = json.loads(path.read_bytes())['study']
    assert study['ranked'][0]['code']==B and study['qualification']['levels'][B]=='L2'
    assert record['status']=='缺资料' and not record['study']['ranked']
    assert not record['packet']['stocks'] and not record['packet']['research'] and not record['reports']
    if missing=='cost_fen':
        assert study['decision']['cost_fen'] is None


@pytest.mark.parametrize('action',['持有','加仓'])
def test_holdings_only_no_unverified_add(formal,monkeypatch,action):
    from ashare import ai_relay, review_receipts, close_proof
    scan,now,options,_ = formal
    options.update(nominate=True,missing=['version'])
    file = paths.DATA/'ai_million/account.json'
    book = json.loads(file.read_bytes())
    book['positions'] = {B:dict(qty=100)}
    file.write_text(json.dumps(book))
    monkeypatch.setattr(ai_relay,'settings',lambda:dict(model='fixture'))
    def plan(task,packet,call):
        assert list(packet['stocks'])==[B] and not packet['research'] and '仅 research 内允许' in task
        return dict(reason='持仓复评',plans=[dict(pick(B),action=action,period='短期',check='10:00',
                                stop=900,objective=1200,until='11:00')])
    monkeypatch.setattr(review_receipts,'ask_logged',plan)
    if action=='加仓':
        with pytest.raises(ValueError,match='缺主动提名'):
            million_jobs.research(scan,now)
    else:
        record = million_jobs.research(scan,now)
        assert record['reports'][0]['plan']['action']=='持有' and close_proof.audit(paths.DATA,record)
    assert json.loads(file.read_bytes())==book


def test_account_review_is_bound_to_original_holdings_and_answer(formal,monkeypatch):
    from ashare import ai_relay, close_proof, review_receipts
    scan,now,_,_ = formal
    file = paths.DATA/'ai_million/account.json'
    book = json.loads(file.read_bytes())
    book['positions'] = {B:dict(qty=100)}
    file.write_text(json.dumps(book))
    monkeypatch.setattr(ai_relay,'settings',lambda:dict(model='fixture'))
    def plan(task,packet,call):
        call.update(returned='fixture',actual_model='fixture',version='isolated',response_id='answer',
                    context_id='context',cost_fen=1,trace=dict(request_sha256='request',response_sha256='reply'))
        return dict(reason='单独复核持仓',plans=[dict(pick(B),action='持有',period='短期',check='10:00',
                                              stop=900,objective=1200,until='11:00')])
    monkeypatch.setattr(review_receipts,'ask_logged',plan)
    record = million_jobs.research(scan,now)
    assert not close_proof.audit(paths.DATA,record)
    assert close_proof.audit(paths.DATA,dict(record,attempts=[]))
    assert close_proof.audit(paths.DATA,dict(record,reports=[],status='主动空仓'))
    record['reports'][0]['plan']['action']='清仓'
    assert '原件与预案不符' in close_proof.audit(paths.DATA,record)


def test_no_retroactive_admission_on_legacy_study(formal):
    scan,now,_,path = formal
    path.parent.mkdir(parents=True)
    legacy = dict(day=DAY,version=scan['finance_version'],scanned=13,ranked=[dict(pick(B),gaps=[])],
                  status='有研究候选',decision=dict(id='old',verified=True),excluded={})
    path.write_text(json.dumps(dict(model='decision',study=legacy)))
    raw = path.read_bytes()
    result = million_jobs.research(scan,now)
    assert result['status']=='缺资料' and not result['packet']['research'] and not result['study']['ranked']
    assert path.read_bytes()==raw


@pytest.mark.parametrize('case',['unique','tied','prior','missing_strategy','same_source','untimed','legacy','same_owner'])
def test_formal_selection_requires_independent_evidence_and_strategy(sample,case):
    from test_strategy_admission import evidence, seal
    from ashare import research_levels
    for q in sample['universe'].values():
        q['groups'] = ['突破']
    stamp = DAY+'T15:05:00+08:00'
    row = dict(quote=dict(source='腾讯',value=dict(amount=15000),received=stamp),
               paired='量价额相符',independent=dict(source='腾讯' if case=='same_source' else '新浪',received=stamp),
               industry=dict(received=stamp,value='机械'),financial=dict(received='2026-12-24' if case=='prior' else stamp),
               flow=dict(source='新浪',published=None if case=='untimed' else stamp,received=stamp,value=dict(net=100)))
    finance = dict(stocks={A:row,B:row},version='sample',cutoff=sample['at'])
    study = dict(digest='fixture',profiles={A:{},B:{}},rounds=[],ranked=[
        dict(code=c,refs=['quote','flow','financial'],rank_sum=n) for c,n in [(A,4),(B,4 if case=='tied' else 5)]])
    panel = dict(digest='fixture',version='sample',cutoff=sample['at'],verified=True,cost_fen=3,
                 decisions={c:dict(opinions={'Cedar':{},'Birch':{},'Maple':{}}) for c in (A,B)})
    saved = dict(panel=panel,attempts=[],model='decision')
    if case=='legacy':
        strategy = dict(id='test',name='测试',revision='v1',group='突破',status='active',reason='隔离验证',
                        owner='甲',criteria='登记基准',expires='2026-12-31T15:00:00+08:00',
                        stress=dict(passed=True,report='压力'),review=dict(passed=True,report='审核',reviewer='乙'))
        for i,key in enumerate(('history','holdout','forward'),1):
            strategy[key] = dict(start=f'2026-0{i}-01',end=f'2026-0{i}-28',n=60,passed=True,report=key)
        seal(strategy)
    elif case!='missing_strategy':
        strategy = evidence()
        if case=='same_owner':
            strategy['review']['reviewer'] = 'ＴＥＳＴ'
        seal(strategy)
    q = research_levels.classify(sample,finance,study,saved,NOW.replace(day=28,hour=15))
    if case=='unique':
        assert q['levels']=={A:'L5',B:'L4'} and q['first']==A and q['formal']==[A,B]
    elif case=='tied':
        assert q['first'] is None and q['tied']==[A,B] and q['counts']['L4']==2
    else:
        assert not q['formal'] and q['first'] is None and q['counts']['L3']==2


@pytest.fixture
def eligible(formal):
    from ashare import evo_store
    from test_strategy_admission import evidence, seal
    scan,now,options,_ = formal
    cert = evidence()
    seal(cert)
    options.update(nominate=True,pick=dict(pick(B),refs=['quote','flow']))
    packet = finance_packet.read(scan, now)
    packet.pop('version')
    scan['universe'][B]['groups'] = ['突破']
    packet['scan_digest'] = evo_store.digest({k:scan.get(k) for k in ('universe','research','flow_source','quote_source')})
    row = packet['stocks'][B]
    row['quote']['value']['amount'] = 120000
    row.update(paired='量价额相符',independent=dict(source='新浪',received=scan['at']),
               industry=dict(received=scan['at'],value='机械'),
               flow=dict(source='新浪',received=scan['at'],published=scan['at'],value=dict(net=100)))
    version = scan['finance_version'] = evo_store.digest(packet)
    evo_store.seal(paths.DATA/'finance-packets'/DAY/(version+'.json'),packet)
    (paths.DATA/'automation'/DAY/'2045-scout-local.json').write_text(json.dumps(scan))
    return scan, now, cert


def test_in_use_strategy_rechecks_originals_and_revocation(eligible):
    from ashare import close_proof
    from test_strategy_admission import seal
    scan,now,cert = eligible
    version = scan['finance_version']
    root = paths.DATA/'ai_million'
    study = million_jobs._study(scan,finance_packet.read(scan,now),root,now,None)
    saved = json.loads((root/'studies'/DAY/(version+'.json')).read_bytes())
    assert study['qualification']['first']==B and close_proof.verified_study(saved,scan,study['decision'])
    original = next((paths.DATA/'evolution/registrations').glob('*.json'))
    moved = original.rename(original.with_suffix('.missing'))
    assert not close_proof.verified_study(saved,scan,study['decision'])
    moved.rename(original)
    seal(dict(cert,status='paused'),now.replace(hour=21))
    assert not close_proof.verified_study(saved,scan,study['decision'])
    assert million_jobs._study(scan,finance_packet.read(scan,now),root,now,None)['status']=='缺资料'


def test_revoked_opening_keeps_only_a_verified_existing_exit(eligible,monkeypatch):
    import shutil
    from ashare import ai_relay, close_proof, review_receipts, session_review, wechat_brief
    from test_strategy_admission import seal
    scan,now,cert = eligible
    home = paths.DATA
    root = home/'data'
    for folder in ('automation','finance-packets','scout-eligibility','evolution','ai_million'):
        shutil.copytree(home/folder,root/folder)
    for name in ('core_only','private_jobs','formal','independent','unified'):
        (home/f'{name}_enabled').touch()
    monkeypatch.setattr(paths,'HOME',home)
    monkeypatch.setattr(paths,'DATA',root)
    monkeypatch.setattr(paths,'DAILY',root/'daily')
    account = root/'ai_million/account.json'
    book = json.loads(account.read_bytes())
    book['positions'] = {A:dict(qty=100)}
    account.write_text(json.dumps(book))
    def plan(task,packet,call):
        call.update(returned='fixture',actual_model='fixture',version='isolated',response_id='answer',
                    context_id='context',cost_fen=1,trace=dict(request_sha256='request',response_sha256='reply'))
        return dict(reason='分别评估',plans=[dict(pick(c),action=action,period='短期',check='10:00',
                    stop=900,objective=1200,until='11:00',**size)
                    for c,action,size in [(B,'买入',{'qty':100}),(A,'清仓',{})]])
    monkeypatch.setattr(ai_relay,'settings',lambda:dict(model='fixture'))
    monkeypatch.setattr(review_receipts,'ask_logged',plan)
    record = million_jobs.research(scan,now)
    target = record['target']
    clock = datetime.fromisoformat(target+'T10:00:00+08:00')
    assert not close_proof.audit(root,record) and len(million_jobs.latest_reports(target))==2
    seal(dict(cert,status='paused'),now.replace(hour=21))
    base = session_review._base(root,clock)
    assert '停止新增' in base['audit'] and not base['formal'] and base['plan']=='已有预案'
    assert list(base['plans'])==[A] and base['plans'][A]['action']=='清仓'
    assert [r['code'] for r in million_jobs.latest_reports(target)]==[A]
    _, message = wechat_brief.scheduled(root,now.replace(hour=22,minute=0))
    assert '仅保留原持仓复评' in str(message) and A in str(message) and B not in str(message)
    assert not close_proof.reviewed_reports(root,dict(record,attempts=[]))[1]
    account.write_text(json.dumps(dict(book,positions={})))
    assert not million_jobs.latest_reports(target)
    _, message = wechat_brief.scheduled(root,now.replace(hour=22,minute=0))
    assert '共 0 项' in str(message) and A not in str(message) and B not in str(message)
    account.write_text(json.dumps(book))
    file = next((root/'evolution/registrations').glob('*.json'))
    file.rename(file.with_suffix('.missing'))
    assert not million_jobs.latest_reports(target) and not session_review._base(root,clock)['plans']
