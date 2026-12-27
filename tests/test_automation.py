from datetime import datetime
import json
import os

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


def test_missing_close_keeps_trial_and_unsettled_positions_separate(local):
    day = '2026-12-18'
    daily._write_text('{}', local/'supplement-close'/f'{day}.json')
    daily._write_text('{}', local/'ai-trial'/day/'A1.json')
    daily._write_text('{}', local/'decision/D1/plans'/f'{day}.json')
    ledger = dict(last_settled='2026-12-17', agent=dict(positions=[{},{}]))
    daily._write_text(json.dumps(ledger), local/'paper/ledger.json')
    checks = auto.inspect_day(day)
    assert not checks['收盘发布']['ok'] and '事后补取' in checks['收盘发布']['detail']
    assert 'market.csv' in checks['收盘发布']['detail']
    assert not checks['A1模拟单']['ok'] and '试跑草稿' in checks['A1模拟单']['detail']
    assert '持仓 2 只' in checks['A1结算']['detail']
    assert '已有预案，尚未结算' in checks['D1结算']['detail']


def test_close_archive_checks_both_dated_pages(local):
    day = '2026-12-17'
    folder = paths.day_dir(day)
    for name, text in [('summary.json', json.dumps({'day': day})), ('published.txt', '已发布'),
                       ('source.txt', '腾讯行情'), ('picks.csv', 'list,code,name,close,boards\n'),
                       ('market.csv', 'trade_date,code,name,pct,amount,close\n2026-12-17,sh600000,浦发银行,0,1000,10\n')]:
        daily._write_text(text, folder/name)
    html = '<script type="application/json" id="universe">' + json.dumps({'day': day, 'lists': {}}) + '</script>'
    md = f'# {auto.report._day(day)} 主板复盘\n\n收盘记录'
    for suffix, text in (('html', html), ('md', md)):
        daily._write_text(text, paths.REPORTS/f'{day}.{suffix}')
    assert auto.inspect_day(day)['收盘发布']['ok']
    for suffix, text in (('html', html), ('md', md)):
        page = paths.REPORTS/f'{day}.{suffix}'
        daily._write_text(text.replace(day, '2026-12-16') if suffix == 'html' else '# 另一天\n旧版', page)
        assert not auto.inspect_day(day)['收盘发布']['ok'], suffix
        daily._write_text(text, page)


def test_no_order_action_and_receipt_deadline(local):
    day = '2026-12-16'
    root = local/'paper'
    order = dict(received_at=day+'T18:33:00+08:00', order=dict(action='none'))
    daily._write_text(json.dumps(order), root/'orders'/f'{day}.json')
    assert '主动无委托，交单回执缺失' in auto.sim_review.order_evidence(root,day)
    for clock, expected in [('18:34','截止前有本地推送回执'),('19:00','回执时间待核')]:
        proof = dict(pushed=True, commit='a'*40, local_time=f'{day}T{clock}:00+08:00')
        daily._write_text(json.dumps(proof), root/'orders'/f'{day}.receipt.json')
        assert expected in auto.sim_review.order_evidence(root,day)


def test_report_does_not_fall_back_to_last_summary(local,monkeypatch):
    daily._write_text('{}',paths.day_dir('2026-12-17')/'summary.json')
    calls = []
    def inspect(day,repair):
        calls.append((day,repair))
        return ['收盘发布'] if len(calls)==1 else []
    monkeypatch.setattr(auto,'_audit',inspect)
    with pytest.raises(ValueError,match='2026-12-18.*收盘发布'):
        auto.run('report',datetime(2026,12,18,22,15))
    auto.run('report',datetime(2026,12,19,11,15))
    assert calls == [('2026-12-18',False)]*2


def test_empty_session_and_targeted_close_failure(local):
    daily._write_text('code',paths.day_dir('2026-12-16')/'auction.csv')
    auto.run_status.append_run('close','error','另一天',datetime(2026,12,18,17))
    auto.run_status.append_run('close','error','补跑失败',datetime(2026,12,19,10),'2026-12-17')
    rows = auto.run_status.day_slots(datetime(2026,12,19,11))['rows']
    assert [(r['day'],r['close']['note']) for r in rows[:2]] == [('2026-12-18','另一天'),('2026-12-17','补跑失败')]


def test_decision_page_checks_feed_and_minute_values_not_only_date_and_version(local):
    day, code, version = '2026-12-16', 'sh600000', 'abcdef123456'
    feed = dict(updated=day+'T16:35')
    table = dict(title='当日盘中快照', rows=[['5 分钟', 1, '09:30–09:35', '+0.00%', '0.00%', '15'],
                                         *[[f'{n} 分钟', 0, '待积累', '—', '—', '—'] for n in (15, 30, 60)]])
    details = {code: {'tables': [table]}}
    page = dict(day=day, stocks={code:{}}, feed=feed, insights={'trend': {'byCode': details}})
    csv = 'day,code,minute,price,delta_volume,interval_issue\n' + ''.join(
        f'{day},{code},09:{minute},10,3,\n' for minute in range(30, 36))
    daily._write_text(csv,local/'minute'/day/'detail.csv')

    def verify():
        html = f'{day} 收盘 {version} 自动研究记录<script id="desk-data">{json.dumps(page)}</script>'
        daily._write_text(html,paths.REPORTS/'决策.html')
        return auto._decision_page(day,version,feed)[0]

    assert verify()
    page['feed'] = dict(updated=day+'T15:40')
    assert not verify()
    page['feed'] = feed
    table['rows'][0][-1] = '14'
    assert not verify()
    details[code]['tables'].clear()
    assert not verify()


def test_same_date_does_not_approve_wrong_equity_and_early_plan(local):
    day = '2026-12-15'
    root = local/'decision'/'D1'
    plan = dict(day=day, target='2026-12-16', sealed=day+'T09:00:00+08:00', version=2, rows=[])
    book = dict(day=day, account=dict(cash=2000000, positions={}), equity=2010000, realized=0)
    ledger = dict(account=dict(id='A1',capital=20000), last_settled=day, days=[day], blocked=None,
                  code_changed=False, agent=dict(equity=[20100]), verdict=dict(account=dict(n=1,equity=20000,vs_capital=0)))
    def inspect():
        daily._write_text(json.dumps(plan), root/'plans'/'2026-12-16.json')
        daily._write_text(json.dumps(book), root/'book'/f'{day}.json')
        daily._write_text(json.dumps(ledger), local/'paper'/'ledger.json')
        checks = auto.inspect_day(day)
        return [checks[k]['ok'] for k in ('D1预案','D1结算','A1结算')]
    assert inspect() == [False,False,False]
    plan.update(sealed=day+'T21:00:00+08:00')
    book.update(equity=2000000)
    ledger['agent']['equity'] = [20000]
    assert inspect() == [True,True,True]


def test_review_rejects_missing_registered_batch_even_without_returns(local):
    from ashare.lab import __main__ as lab
    day = '2026-12-15'
    key = lab.version()
    root = local/'research'/'model-lab'
    reg = dict(registered='2026-12-04',history={},years=1,wins=0)
    stages = {'9':dict(gate=dict(**reg,pending=1)), '8':dict(metrics=dict(gate={}))}
    for stage in stages.values():
        stage.update(title='测试',summary='摘要',lines=['正文'])
    report = dict(day=day,start=day,version=key,stages=stages,verified=[],days=1,rows=1,coverage={})
    daily._write_text(json.dumps(report),root/'latest.json')
    daily._write_text(lab.markdown(report),paths.REPORTS/'模型研究.md')
    for file in ('three-day','registry'):
        daily._write_text(json.dumps({'versions':{key:dict(**reg,pending={})}}),root/'versions'/f'{file}.json')
    checks = {'模型研究':dict(ok=True)}
    text = auto.sim_review.write(day,checks)
    assert not checks['模型研究']['ok'] and '前向批次或登记基准' in text


def test_local_pages_detect_stale_content_and_restore_without_faking_quotes(local,monkeypatch):
    from ashare import web_radar, web_stock
    day = '2026-12-15'
    feed = dict(day=day,updated=day+'T21:45',reports={},news={})
    base = dict(day=day,updated='21:45',stocks={'sh600000':{}},disclosureVersion=web_stock.disclosure_version(feed))
    daily._write_text(json.dumps(base),local/'dialogue/close.json')
    daily._write_text(f'<script id="stock-data">{json.dumps(base)}</script>',paths.REPORTS/'个股分析.html')
    stock = dict(outside=True,valid=0,expected=1,events=[],at='15:00',issue='缺档')
    row = dict(day=day,through='15:00',prior='2026-12-14',reconstructed=False,missing=['15:00 轮巡'],stocks={'sh600000':stock})
    raw = local/'minute'/day/'radar.json'
    daily._write_text(json.dumps(row),raw)
    monkeypatch.setattr(paths,'private_jobs',lambda:True)
    def issues():
        bad = []
        auto._local_pages(day,feed,lambda name,ok,detail:bad.append(name) if not ok else None)
        return set(bad)
    web_radar.write(raw.parent.parent)
    assert issues() == {'名单外轮巡'}
    for name in ('消息中心','行情问答','盘中跟踪','个股分析'):
        page = paths.REPORTS/f'{name}.html'
        text = page.read_text(encoding='utf8')
        page.unlink()
        assert issues() == {'名单外轮巡',name+'页'}
        daily._write_text(text.replace(day,'2026-12-14'),page)
        assert issues() == {'名单外轮巡',name+'页'}
        daily._write_text(text,page)
    row['missing'].append('14:59 轮巡')
    daily._write_text(json.dumps(row),raw)
    assert issues() == {'名单外轮巡','消息中心页','盘中跟踪页'}
    web_radar.write(raw.parent.parent)
    assert issues() == {'名单外轮巡'} and json.loads(raw.read_bytes()) == row
    tomorrow = raw.parent.parent/'2026-12-16/radar.json'
    daily._write_text(json.dumps(dict(row,day='2026-12-16',through='10:36')),tomorrow)
    assert {'盘中跟踪页','消息中心页'} <= issues()
    web_radar.write(raw.parent.parent)
    assert issues() == {'名单外轮巡'}
    raw.unlink()
    web_radar.write(raw.parent.parent)
    assert {'名单外轮巡','盘中跟踪页','消息中心页'} <= issues()
    daily._write_text(json.dumps(row),raw)
    web_radar.write(raw.parent.parent)
    feed['reports']['sh600000'] = {'period':'2026-09-30'}
    assert issues() == {'名单外轮巡','个股分析页','行情问答页'}


def test_factor_page_follows_archive_not_registration(local):
    file = paths.REPORTS/'因子研究.html'
    for through,end,ok in [('2026-12-11','2026-12-14',True), ('2026-12-14','2026-12-11',False)]:
        payload = json.dumps(dict(through=through,archive=dict(end=end)))
        daily._write_text(f'<script id="factor-data">{payload}</script>',file)
        assert auto._page_ok('因子研究','2026-12-14','') is ok


def test_recap_pair_with_next_auction_and_missing_template(local):
    day = '2026-12-11'
    folder = paths.REPORTS
    html = '<script type="application/json" id="universe">{"day":"2026-12-11"}</script>' + auto.web.AUCTION_SLOT + '<main>正文</main>'
    md = '# 12月11日（周五） 主板复盘\n\n正文\n'
    for name in ('最新',day):
        daily._write_text(html,folder/f'{name}.html')
        daily._write_text(md,folder/f'{name}.md')
    assert auto._page_ok('最新',day,'')
    section = '<section id="auction" class="auction" data-day="2026-12-14">竞价</section>'
    daily._write_text(html.replace(auto.web.AUCTION_SLOT,section),folder/'最新.html')
    assert not auto._page_ok('最新',day,'')
    daily._write_text(md.replace('正文','## 今早竞价（12月14日（周一） 9:25，昨晚名单）\n\n正文'),folder/'最新.md')
    assert auto._page_ok('最新',day,'')
    (folder/f'{day}.md').unlink()
    assert not auto._page_ok('最新',day,'')


def test_decision_audit_matches_codes_funds_and_method_names(local):
    day = '2026-12-11'
    decision = local/'decision'
    plan = dict(day=day,target='2026-12-14',sealed=day+'T21:00:02+08:00',dataTime=day+'T21:00',rows=[dict(code='sh600000')])
    feed = dict(day=day,updated=plan['dataTime'],news={'sh600000':dict(rows=[])},reports={'sh600000':dict(roe=0)},
                quotes={'sh600000':dict(pb=1)},funds={c:{day:[1]} for c in ('sh510300','sh510880')})
    groups = {k:[] for k in strategy_review.METHODS}
    research = dict(day=day,count=1,checked=1,source=feed['updated'],groups=groups)
    daily._write_text(json.dumps(plan),decision/'D1'/'plans'/'2026-12-14.json')
    def check():
        daily._write_text(json.dumps(feed),decision/f'{day}.json')
        daily._write_text(json.dumps(research),decision/'research'/f'{day}.json')
        result = auto.inspect_day(day)
        return result['决策补数']['ok'], result['八类自动研究']['ok']
    assert check() == (True,True)
    feed['updated']=research['source']='2026-12-11T16:10:00Z'
    assert check() == (False,False)
    feed['updated']=research['source']=day+'T21:01'
    assert not check()[0]
    feed['updated']=research['source']=plan['dataTime']
    feed['quotes']['sh600001'] = feed['quotes'].pop('sh600000')
    assert not check()[0]
    feed['quotes']['sh600000'] = dict(pb=1)
    feed['funds']['sh510500'] = feed['funds'].pop('sh510300')
    groups['其他'] = groups.pop('红利投资')
    assert check() == (False,False)


def test_tracking_requires_every_list_entry_even_before_settlement(local):
    day='2026-12-11'
    folder=paths.day_dir(day)
    daily._write_text('{}',folder/'summary.json')
    daily._write_text('list,code\nfirst,sh600000\nbreakout,sh600000\n',folder/'picks.csv')
    daily._write_text(f'date,list,code\n{day},first,sh600000\n{day},breakout,sh600000\n',local/'picks.csv')
    header='date,list,code,day1,d2,d3,exit\n'
    first=f'{day},first,sh600000,,,,\n'
    other=f'{day},breakout,sh600000,,,,\n'
    daily._write_text(header+first+other,local/'track.csv')
    assert auto.inspect_day(day)['名单跟踪']['ok']
    daily._write_text(header+first+first,local/'track.csv')
    result=auto.inspect_day(day)['名单跟踪']
    assert not result['ok'] and '缺 1 条' in result['detail'] and '重复 1 条' in result['detail']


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


def test_noon_repair_updates_automatic_note_and_checks_page(local,monkeypatch):
    day = '2026-12-16'
    folder = paths.day_dir(day)
    daily._write_text('code,name\nsh600000,浦发银行\nsz000001,平安银行',daily.INFO)
    csv = 'code,name,pct,amount,net_main\nsh600000,浦发银行,1,200000000,100000000\n'
    daily._write_text(csv,folder/'midday.csv')
    daily._write_text('东财',folder/'midday_source.txt')
    monkeypatch.setattr(auto,'_running',lambda name:False)
    monkeypatch.setattr(sources,'trade_days',lambda start,end:[end])
    monkeypatch.setattr(daily,'_request_refresh',lambda:None)
    calls = []
    def command(module,cmd,*args):
        calls.append(cmd)
        if cmd == 'midday':
            daily._write_text(csv+'sz000001,平安银行,-2,5000,-200',folder/'midday.csv')
            daily._write_snapshot(daily._read_csv(folder/'midday.csv'),folder/'midday.csv',
                                  folder/'midday_source.txt',sources.SINA_SOURCE)
        else:
            daily.add_note(args[0],(local/'automation'/args[1]).read_text('utf8'),datetime.fromisoformat(day+' 12:15'))
    monkeypatch.setattr(auto,'_call',command)
    auto.run('noon',datetime.fromisoformat(day+' 11:50'))
    first = daily._notes()
    assert '覆盖不足' in first['items'][0]['text']
    assert '合计未核实' in first['items'][0]['text']
    auto.run('window',datetime.fromisoformat(day+' 12:15'))
    auto.run('noon',datetime.fromisoformat(day+' 12:30'))
    assert calls == ['note','midday','note']
    corrected = daily._notes()
    assert corrected['items'][0]['text'] == '午间快照中主板上涨 1 家，下跌 1 家，涨跌幅中位数 -0.50%。主板主力合计未核实。'
    for notes,ok in [(first,False),(corrected,True)]:
        data = json.dumps(dict(day=day,notes=notes))
        daily._write_text(f'<script id="page-data">{data}</script>',paths.REPORTS/'盘中.html')
        assert auto._page_ok('盘中',day,'') is ok
    daily._write_text('东财',folder/'midday_source.txt')
    assert not auto.inspect_day(day)['午休点评']['ok']
    auto._note(day,'noon')
    assert '合计 +1.0 亿元' in daily._notes()['items'][0]['text']
    daily._write_text(csv+'sz000001,平安银行,-2,5000,-9000',folder/'midday.csv')
    daily._write_snapshot(daily._read_csv(folder/'midday.csv'),folder/'midday.csv',folder/'midday_source.txt','东财')
    assert '合计未核实' in auto._text(day,'noon')


def test_close_note_retries_without_overwriting_manual_edits(local,monkeypatch):
    day = '2026-12-16'
    folder = paths.day_dir(day)
    daily._write_text('已发布',folder/'published.txt')
    daily._write_text('trade_date,code,name,pct,amount,close\n'+day+',sh600000,浦发银行,1,5000,10',folder/'market.csv')
    daily._write_text(json.dumps(dict(day=day,up=1)),folder/'summary.json')
    monkeypatch.setattr(sources,'trade_days',lambda start,end:[end])
    monkeypatch.setattr(daily,'_request_refresh',lambda:None)
    stamp = datetime.fromisoformat(day+' 16:05')
    calls = []
    def command(module,cmd,slot,file):
        calls.append(cmd)
        if len(calls) == 2:
            raise OSError('写入失败')
        daily.add_note(slot,(local/'automation'/file).read_text('utf8'),stamp)
        if len(calls) == 3:
            raise OSError('发布失败')
    monkeypatch.setattr(auto,'_call',command)
    auto._note(day,'close')
    daily._write_text(json.dumps(dict(day=day,up=2)),folder/'summary.json')
    with pytest.raises(OSError,match='写入失败'):
        auto._note(day,'close')
    assert '上涨 1 家' in daily._notes()['items'][0]['text']
    with pytest.raises(OSError,match='发布失败'):
        auto._note(day,'close')
    assert '上涨 2 家' in daily._notes()['items'][0]['text']
    assert auto.inspect_day(day)['收盘后点评']['detail'] == '与快照一致'
    daily.add_note('close','人工补充',stamp)
    auto._note(day,'close')
    assert len(calls) == 3 and daily._notes()['items'][0]['text'] == '人工补充'


def test_missing_day_repairs_close_first_and_does_not_backfill_intraday(local,monkeypatch):
    calls=[]
    monkeypatch.setattr(auto,'_call',lambda *args:calls.append(args))
    issues=auto._audit('2026-12-14',True)
    assert calls==[('ashare','close')]
    assert {'竞价','午间','分钟采样与核对','A2模拟单'} <= set(issues)
    assert 'A2结算' not in issues
    assert '待核' in (paths.REPORTS/'自动运行.html').read_text(encoding='utf8')


def test_year_boundary_and_local_snapshot_run_only_in_audit(local,monkeypatch):
    monkeypatch.setattr(auto.exchange_calendar, 'HOLIDAYS', {2026: auto.exchange_calendar.HOLIDAYS[2026]})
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
        status,detail=auto.run('window',datetime.fromisoformat('2026-12-14 '+when))
        assert status=='skip' and '原任务' in detail
    monkeypatch.setattr(auto,'_running',lambda name:False)
    with pytest.raises(ValueError,match='已过采集时间'):
        auto.run('window',datetime.fromisoformat('2026-12-14 09:33'))
    for when in ('2026-12-13 09:28','2026-12-14 13:00','2026-12-14 19:00'):
        auto.run('window',datetime.fromisoformat(when))
    assert calls==[]


def test_window_late_records_missing_without_fake_completion(local,monkeypatch):
    logs=[]
    monkeypatch.setattr(daily,'log',logs.append)
    monkeypatch.setattr(auto,'_call',lambda *args:pytest.fail('超窗不能补采'))
    for when in ('09:49','21:15'):
        status,detail=auto.run('window',datetime.fromisoformat('2026-12-15 '+when))
        assert status=='skip' and '跳过' in detail and '缺档' in detail and '竞价' in detail
        assert '完成' not in logs[-1] and detail in logs[-1]
    assert 'A1' in detail and 'A2' in detail and '午间' in detail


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
            daily._write_snapshot(daily._read_csv(folder/'midday.csv'),folder/'midday.csv',folder/'midday_source.txt','东财')
        elif cmd=='close':
            daily._write_text('已发布',folder/'published.txt')
            daily._write_text(json.dumps(dict(day=day)),folder/'summary.json')
            daily._write_text('trade_date,code,name,pct,close,amount\n'+day+',sh600000,浦发银行,1,10,5000',folder/'market.csv')
    monkeypatch.setattr(auto,'_call',repair)
    daily._write_text('code,name,pct,amount,net_main\nsh600000,浦发银行,1,5000,0',folder/'midday.csv')
    daily._write_text('东财',folder/'midday_source.txt')
    assert flow_audit.batch(folder,True,1).issue=='午间档无日期凭据'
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


def test_missed_cutoffs_distinguish_upstream_from_missing_submissions(local):
    day = '2026-12-15'
    folder = local/'research'/'model-lab'/'blind'/day
    missing = auto.inspect_day(day)
    assert '上游题包未就绪' in missing['匿名盲评']['detail']
    assert '上游复盘未就绪' in missing['A2模拟单']['detail']
    packets = review._packets({'a'*16:dict(date=day,horizon=3,facts={})})
    for role, hour in [('analyst',16), ('challenge',21)]:
        target = folder/f'{role}.json'
        daily._write_text(json.dumps(packets[role]),target)
        stamp = datetime(2026,12,15,hour,47,tzinfo=auto.decision_feed.BJ).timestamp()
        os.utime(target,(stamp,stamp))
    result = auto.inspect_day(day)
    text = result['匿名盲评']['detail']
    assert not result['匿名盲评']['ok'] and 'Birch 有题未交' in text and 'Maple 缺答卷' in text
    assert '截止后 12-15 21:47' in text and '已过 21:38' in text
    assert '已过 19:00' in result['A1模拟单']['detail']
    for role in ('analyst','challenge'):
        daily._write_text(json.dumps(review._packets({})[role]),folder/f'{role}.json')
    assert auto.inspect_day(day)['匿名盲评'] == {'ok':True,'detail':'无题'}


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
    study=dict(autoResearch=dict(day=prior,groups=groups,source=prior+'T20:45'),fallback=False)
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
    monkeypatch.setattr(auto.sim_review,'_research',lambda day: ['隔离研究报告 '+day])
    assert auto._audit('2026-12-14',True)==[]
    assert '隔离研究报告 2026-12-14' in (paths.REPORTS/'模拟与归因.md').read_text(encoding='utf8')
    assert calls==['2026-12-14',('ashare.decision_feed','offline')]
