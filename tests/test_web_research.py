import hashlib
import json
from datetime import date, datetime

from ashare import daily, live, paths, scout_review, web, web_research
from test_scout_independent import A, B, C, DAY, TARGET, market
from test_scout_monitor import _slot


def _market_page(market, monkeypatch):
    from ashare import minute, radar, scout_archive as store, scout_monitor

    data, clock = market
    scan = store.scout.build(DAY)
    for candidate in scan['candidates']:
        stock = scan['universe'][candidate['code']]
        stock.update(origin='首板', pct=10)
        candidate.update(name=stock['name'], industry='银行', origin='首板')
    scan['coverage'] = '当日初筛 3 只'
    monkeypatch.setattr(store.scout, 'build', lambda day: scan if day == DAY else dict(
        day=day, coverage='未完成收盘初筛', candidates=[], industries=[], gaps=[]))
    version = store.freeze(DAY, 'seal', discovery=data)
    clock[0] = datetime.fromisoformat(TARGET+'T17:00:00+08:00')
    folder = paths.DATA/'minute'/TARGET
    for hm, price in [('09:30', 10.10), ('09:31', 10.22), ('09:32', None)]:
        _slot(folder, 'slots', hm, [] if price is None else [(A, '甲', 10, price)])
    daily._write_text(f'code,name,trade_date,preclose,open,close,volume\n{A},甲,{TARGET},10,10,10.15,300\n',
                      paths.day_dir(TARGET)/'market.csv')
    monitor = scout_monitor.Monitor(TARGET, closed=True)
    radar.replay(folder, dict(day=TARGET, codes=[A]), dict(day=TARGET, prior=DAY, start=0, names={},
                 groups=[], history={}), minute.SLOTS[:3], monitor=monitor)
    file = folder/'scout-monitor.json'
    record = monitor.finish('09:32')
    record['batches'][0]['stocks'][A]['private'] = 'DO_NOT_EMBED'
    radar._save(record, file)
    return file, version


def test_market_and_daily_monitor_have_separate_dates(market, monkeypatch):
    file, version = _market_page(market, monkeypatch)
    days = web_research.build(date.fromisoformat(TARGET))
    scan = days[DAY]['scout']
    assert scan['independent'] and scan['market'][A]['high'] == 10.2
    assert scan['market'][B]['status'] == '待核' and '可见财报' in scan['market'][B]['reasons']
    assert scan['market'][C]['status'] == '放弃' and not scan['eligibility']['plans']
    assert not days[DAY]['monitor'] and 'market' not in days[TARGET]['scout']
    batch, = days[TARGET]['monitor']['batches']
    assert batch['version'] == version and batch['source'] == DAY
    assert [r['observe'] for r in batch['changes']] == [A, None, None, A]
    assert batch['changes'][1]['lost'] == [dict(code=A, price=10.22, issue='超过封存上限')]
    assert batch['changes'][2]['waiting'] == A
    assert batch['stocks'][A]['results'][0]['pct'] == 1.5
    assert 'DO_NOT_EMBED' not in web_research.page(days)
    record = json.loads(file.read_bytes())
    for change in (dict(version='other'), dict(day=TARGET), dict(horizon=2), dict(order=[B])):
        file.write_text(json.dumps(dict(record, batches=[record['batches'][0] | change])), encoding='utf8')
        result = web_research._monitor(TARGET, days)
        assert result['rejected'] == 1 and not result['batches']
    file.write_text(json.dumps(dict(record, day=DAY)), encoding='utf8')
    assert not web_research._monitor(TARGET, days)['batches']
    file.write_text(json.dumps(record), encoding='utf8')
    (paths.DATA/'decision'/f'{DAY}.json').write_text('{}', encoding='utf8')
    changed = web_research.build(date.fromisoformat(TARGET))
    assert 'market' not in changed[DAY]['scout'] and not changed[TARGET]['monitor']['batches']


def test_research_replay_rejects_wrong_day_gaps_and_changed_files(tmp_path, monkeypatch):
    from ashare import minute, research_evidence

    monkeypatch.setattr(paths, 'DATA', tmp_path)
    day, code = '2026-12-18', 'sz002248'
    folder = tmp_path / 'research-evidence' / day / 'minute'
    folder.mkdir(parents=True)
    file = folder / f'tencent-{code}.json'
    points = [slot.replace(':', '') + ' 10 100 100000' for slot in minute.SLOTS[:-1]]
    points.extend(['1500 11 110 111000', '1530 11 500 540000'])
    quote = dict(close=11, volume=110, amount=111000)

    def replay(stamp='20261218', data=points, damaged=False):
        content = dict(code=0, data={code: dict(data=dict(date=stamp, data=data))})
        raw = json.dumps(content).encode()
        file.write_bytes(raw + (b' ' if damaged else b''))
        receipt = dict(url=research_evidence.MINUTE_URL+code, status=200, received='2026-12-19T09:00:00+08:00',
                       file=file.name, sha256=hashlib.sha256(raw).hexdigest())
        (folder / 'receipts.jsonl').write_text(json.dumps(receipt), encoding='utf8')
        rows = {code: {}}
        research_evidence.attach_minutes(day, {code: quote}, rows)
        return rows[code].get('minute')

    result = replay()
    assert (result['points'], result['first'], result['last']) == (242, '15:00', 11000)
    assert replay(stamp='20261217') is None
    assert replay(data=points[1:]) is None
    assert replay(damaged=True) is None
    quote['volume'] = 500
    assert replay() is None


def test_observations_keep_mixed_flows_and_mismatched_auction_empty(tmp_path, monkeypatch):
    from ashare import sources

    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    day, code = '2026-12-18', 'sz002248'
    for d, source in [('2026-12-16', '东财'), ('2026-12-17', sources.SINA_SOURCE)]:
        f = paths.day_dir(d)
        f.mkdir(parents=True)
        (f/'source.txt').write_text(source, encoding='utf8')
        (f/'market.csv').write_text(f'code,name,amount,net_main,trade_date\n{code},华东数控,100,-20,{d}\n', encoding='utf8')
    folder = paths.day_dir(day)
    folder.mkdir(parents=True)
    (folder/'auction.csv').write_text(f'code,name,pct,amount,close\n{code},华东数控,0,100,10\n', encoding='utf8')
    q = dict(open=10.1, preclose=10, close=10.37, amount=1000)
    row = web_research._observations(day, {code:'华东数控'}, {code:q}, {code:51}, sources.SINA_SOURCE)['rows'][code]
    assert row['flows'] == [None, -20, 51]
    assert row['auction'] is None and row['noon'] is None
    (folder/'midday_source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    (folder/'midday.csv').write_text(f'code,name,amount,net_main\n{code},华东数控,500,-550\n', encoding='utf8')
    row = web_research._observations(day, {code:'华东数控'}, {code:q}, {code:51}, sources.SINA_SOURCE)['rows'][code]
    assert row['noon'] is None and '超过同期成交额' in row['noonIssue']


def test_record_scope_and_review(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    day = '2026-12-16'
    folder = tmp_path / 'ai-runs' / day
    folder.mkdir(parents=True)
    file = folder / 'close-20261216-160000-000000.json'
    record = dict(at=day+'T16:00:00+08:00', prospective=True, config={'other': 'EXCLUDED'},
                  packet=dict(date=day, facts='上涨 644 家，下跌 2350 家', other='EXCLUDED'),
                  answer=dict(date=day, summary='偏弱', counter='分化', verify='看家数差',
                              invalidate=dict(op='>', value=0), other='EXCLUDED'))
    file.write_text(json.dumps(record), encoding='utf-8')
    proof = dict(source=hashlib.sha256(file.read_bytes()).hexdigest(), target='2026-12-17',
                 up=1255, down=1651, spread=-396, invalidated=False, at='2026-12-17T21:40:00+08:00')
    file.with_suffix('.review').write_text(json.dumps(proof), encoding='utf-8')
    days = web_research.build(date(2026, 12, 18))
    assert days[day]['runs'][0]['review']['spread'] == -396
    assert not days['2026-12-18']['runs']
    assert 'EXCLUDED' not in web_research.page(days)
    for change in (dict(source='wrong'), dict(target='2026-12-18'), dict(spread=396), dict(invalidated=True)):
        file.with_suffix('.review').write_text(json.dumps(proof | change), encoding='utf-8')
        assert 'review' not in web_research.build(date(2026, 12, 18))[day]['runs'][0]
    record['packet']['date'] = '2026-12-15'
    file.write_text(json.dumps(record), encoding='utf-8')
    assert web_research.build(date(2026, 12, 18))[day]['invalid'] == 1


def test_local_entry_excluded_from_copies_and_online(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'REPORTS', tmp_path)
    (tmp_path / 'AI研究.html').write_text('PRIVATE', encoding='utf-8')
    local = live.page({}, research=True)
    assert 'AI研究.html' in local
    assert 'AI研究.html' not in web.copy_page(local, web.COPY_PAGES)
    assert 'AI研究.html' not in live.page(online=True, research=True)
    assert daily._pages() == {}


def test_retrospective_isolated_from_close_and_changed_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    day, code = '2025-12-17', 'sh600000'
    file = tmp_path / 'decision/D1/plans/2025-12-18.json'
    file.parent.mkdir(parents=True)
    row = dict(code=code, name='原名', why=['趋势领先'], against=['资金流出'], caution=[], missing=[],
               reason='PRIVATE_SIMULATION')
    data = dict(day=day, target='2025-12-18', rows=[row])
    file.write_text(json.dumps(data), encoding='utf8')
    evidence = scout_review.packet(day, code)
    scout_review.save(day, dict(code=code, digest=evidence['digest'], analyst='研究者', finding='待观察',
                                counter='资金流出', verify='次日核对'))
    days = web_research.build(date.fromisoformat(day))
    assert not days[day]['runs']
    assert days[day]['reviews'][0]['facts'] == ['趋势领先', '资金流出']
    assert 'PRIVATE_SIMULATION' not in web_research.page(days)
    row['against'] = []
    file.write_text(json.dumps(data), encoding='utf8')
    assert scout_review.records(day) == ([], 1)


def test_recovered_review_uses_original_evidence_without_d1(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    day, code = '2025-12-18', 'sh600000'
    original = tmp_path / 'supplement-close' / f'{day}-sources' / 'review-input.json'
    original.parent.mkdir(parents=True)
    bundle = dict(day=day, stocks={code: dict(name='浦发银行', facts=['事后补取，收盘 10.41 元'])})
    original.write_text(json.dumps(bundle), encoding='utf8')
    evidence = scout_review.packet(day, code)
    assert evidence['file'] == original.relative_to(tmp_path).as_posix()
    scout_review.save(day, dict(code=code, digest=evidence['digest'], analyst='研究者', finding='回看',
                                counter='资金待核', verify='核查成交'))
    notes, invalid = scout_review.records(day)
    assert not invalid and notes[0]['facts'] == ['事后补取，收盘 10.41 元']
    bundle['stocks'][code]['facts'] = ['改动后的报价']
    original.write_text(json.dumps(bundle), encoding='utf8')
    assert scout_review.records(day) == ([], 1)
