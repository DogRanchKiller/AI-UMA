import json
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from ashare import exchange_calendar, paths, scout, scout_archive as store, sources


DAY = '2026-12-17'
LEADER = 'sh603626'
PEER = 'sz000001'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    monkeypatch.setattr(paths, 'SEED', tmp_path/'raw')
    folder = paths.day_dir(DAY)
    folder.mkdir(parents=True)
    (folder/'summary.json').write_text(json.dumps(dict(day=DAY, zt=1)), encoding='utf8')
    (folder/'source.txt').write_text('东财', encoding='utf8')
    (folder/'midday_source.txt').write_text('东财', encoding='utf8')
    frame = pd.DataFrame([
        [LEADER, '甲', 12, 2, 100, 10000, 500, '电子'],
        [PEER, '乙', 10, -1, 100, 10000, 0, '电子'],
        ['sz000002', '*ST丙', 20, 9, 100, 10000, 300, '电子'],
        ['sh600000', '停牌', 8, 0, 0, 0, 0, '金融'],
    ], columns=['code', 'name', 'close', 'pct', 'volume', 'amount', 'net_main', 'industry'])
    frame['trade_date'] = DAY
    frame.to_csv(folder/'market.csv', index=False)
    frame.loc[:, 'amount'] = 6000
    frame.loc[:, 'net_main'] = [700, 0, 300, 0]
    frame.to_csv(folder/'midday.csv', index=False)
    (folder/'picks.csv').write_text('code,list,close\nsz000001,first,10\nsz000001,first,10\n'
                                    'sz000002,ladder,20\nsh600000,pullback,8\n', encoding='utf8')
    (folder/'zt.csv').write_text('code\nsz000001\n', encoding='utf8')
    return folder


def test_partial_industry_only_supplements_missing_facts(archive):
    from ashare import evo_store, finance_packet
    frame = pd.read_csv(archive/'market.csv')
    frame.loc[frame.code==PEER,'industry'] = '-'
    frame.to_csv(archive/'market.csv',index=False)
    scan = scout.build(DAY)
    at = datetime.fromisoformat(DAY+'T20:40:00+08:00')
    receipt = dict(as_of=DAY,received=at.isoformat(),source='BaoStock 证监会行业分类',
                   market_sha256=scan['market_sha256'],labels={LEADER:'制造业',PEER:'银行'},updated={LEADER:DAY,PEER:DAY})
    path = paths.DATA/'research-evidence'/DAY/'industry.json'
    evo_store.seal(path,dict(receipt,digest=evo_store.digest(receipt)))
    final = scout.build(DAY,industry_at=at)
    assert final['industries']==scan['industries'] and final['universe'][LEADER]['industry']=='电子'
    assert 'industry' not in finance_packet.build(final,at-timedelta(seconds=1))['stocks'][PEER]
    rows = finance_packet.build(final,at)['stocks']
    assert rows[PEER]['industry']==dict(source=receipt['source'],value='银行',published=DAY,received=at.isoformat(),quality='原档')
    assert rows[LEADER].get('industry',{}).get('source') != receipt['source']
    assert 'industry' not in finance_packet.build(dict(final,market_sha256='错版'),at)['stocks'][PEER]


def _bars():
    # 甲除权前的原始价比当前高，按复权价才是新高。下一交易日大跌不能影响判断。
    end = date.fromisoformat(DAY)
    sessions = [end - timedelta(days=i) for i in range(110) if exchange_calendar.is_session(end - timedelta(days=i))]
    data = []
    for i, d in enumerate(sessions[:61]):
        price = 12 if not i else 11 if i < 20 else 20
        data.extend([(str(d), LEADER, price, 100, 2 if i < 20 else 1), (str(d), PEER, 10, 100, 1)])
    data.append(('2026-12-18', LEADER, 6, 100, 2))
    return pd.DataFrame(data, columns=['date', 'code', 'close', 'volume', 'adj'])


def test_groups_peers_and_split_with_date_cutoff(archive):
    _bars().to_csv(paths.DATA/'bars.csv.gz', index=False)
    (archive/'picks.csv').write_text('code,list,close\nsz000001,first,10\nsz000001,first,10\n', encoding='utf8')
    report = scout.build(DAY)
    json.dumps(report, allow_nan=False)
    assert len(report['industries']) == 1
    assert '上涨 1/2 家' in report['industries'][0]['detail']
    assert '全天净流入 1/2 家' in report['industries'][0]['detail']
    assert [(c['code'], c['group']) for c in report['candidates']] == [
        (LEADER, '趋势波段'), (LEADER, '收盘新高'), (PEER, '首板')]
    leader, high, peer = report['candidates']
    assert leader['origin'] == high['origin'] == '四榜外'
    assert '另 1 家同行中位数 +20.00 个百分点' in leader['reason']
    assert '东财全天净流入 0.05 万元' in leader['reason']
    assert '午后净流出 0.02 万元' in leader['risk']
    assert '全天净额为零' in peer['reason']
    assert report['lists_ok']
    rows = {r['code']: r for r in report['research']['candidates']}
    facts = {s['kind']: s for s in rows[LEADER]['sources']}
    assert facts['相对趋势']['fact']['peer'] == rows[LEADER]['evidence']['相对趋势'] == 20
    assert facts['午后净额']['stance'] == '反对' and facts['午后净额']['fact'] == -200
    assert facts['行情']['source_id'] == facts['全天净额']['source_id'] == facts['午后净额']['source_id']
    assert all(s['visible'] == '' for s in rows[LEADER]['sources']) and rows[LEADER]['gaps']
    zero = {s['kind']: s for s in rows[PEER]['sources']}
    assert zero['全天净额']['fact'] == zero['午后净额']['fact'] == 0
    assert not rows[PEER]['flow_missing']


def test_steady_growth_without_sector_does_not_require_four_lists(archive):
    frame = pd.read_csv(archive/'market.csv')
    frame.loc[2, 'name'] = '＊ＳＴ丙'
    frame['industry'] = ''
    frame.to_csv(archive/'market.csv', index=False)
    (archive/'picks.csv').write_text('code,list,close\nsz000001,first,10\n', encoding='utf8')
    bars = _bars().astype({'close':float}).sort_values('date')
    prior = bars.date.le(DAY)
    bars['adj'] = 1
    a = prior & bars.code.eq(LEADER)
    bars.loc[a, 'close'] = [14]*40 + [10+i*.1 for i in range(21)]
    b = prior & bars.code.eq(PEER)
    bars.loc[b, 'close'] = [10]+[12,10]*30
    bars.to_csv(paths.DATA/'bars.csv.gz', index=False)
    scan = scout.build(DAY)
    assert scan['research']['coverage']['main']==2
    assert scan['research']['coverage']['outside']==1
    assert scan['universe'][LEADER]['groups']==[]
    assert scan['universe'][LEADER]['research_themes']==['低波稳步走强']
    row = next(r for r in scan['research']['candidates'] if r['code']==LEADER)
    assert row['volatility_band']=='低波' and row['evidence']['低波趋势']['up_days']==20
    assert '相对趋势' not in row['evidence'] and row['simulated'] and row['personal']
    assert LEADER in scan['research']['without_flow']


def test_conflicting_duplicate_is_not_a_complete_list(archive):
    (archive/'picks.csv').write_text('code,list,close,boards\nsz000001,first,10,1\nsz000001,first,10,2\n', encoding='utf8')
    scan = scout.build(DAY)
    assert not scan['lists_ok'] and scan['universe'][LEADER]['origin'] == '四榜归属待核'
    assert scan['universe'][PEER]['groups'] == ['首板']


def test_sources_distinguish_visibility_collection_and_disclosure(archive):
    market = pd.read_csv(archive/'market.csv')
    market['available_at'] = [DAY+'T07:02:00Z', DAY+'T15:01', '', '']
    market['flow_available_at'] = DAY+'T15:04:00+08:00'
    market['collected_at'] = DAY+'T16:00:00+08:00'
    market.to_csv(archive/'market.csv', index=False)
    company = dict(period='2026-09-30', published='2026-10-28', profit=0, yoy=1, ocf=2, source='新浪')
    feed = dict(day=DAY, updated=DAY+'T17:00+08:00', reports={LEADER: company,
                PEER: dict(company, available_at='2026-10-28T18:00:00+08:00')}, quotes={}, news={}, funds={})
    (paths.DATA/'decision').mkdir()
    (paths.DATA/'decision'/f'{DAY}.json').write_text(json.dumps(feed), encoding='utf8')
    candidates = scout.build(DAY)['research']['candidates']
    rows = {r['code']: {s['kind']: s for s in r['sources']} for r in candidates}
    assert rows[LEADER]['行情']['visible'] == DAY+'T15:02:00+08:00'
    from hashlib import sha256
    from ashare import investment
    from datetime import datetime
    quote = rows[LEADER]['行情']
    assert quote['market_sha256'] == sha256((archive/'market.csv').read_bytes()).hexdigest()
    assert quote['collected_at'] == DAY+'T16:00:00+08:00'
    cutoff = datetime.fromisoformat(quote['collected_at'])
    assert not investment._evidence_visible(quote, DAY, datetime.fromisoformat(DAY+'T15:59:59+08:00'))
    assert investment._evidence_visible(quote, DAY, cutoff)
    for flags in (dict(collected_at=None), dict(conflict=True), dict(stale=True), dict(issues=['过期报价'])):
        assert not investment._evidence_visible(dict(quote, **flags), DAY, cutoff)
    assert rows[LEADER]['行情']['required'] is True
    assert rows[LEADER]['经营']['visible'] == rows[PEER]['行情']['visible'] == ''
    for kind in ('经营', '归母利润非正'):
        record = rows[LEADER][kind]
        assert record['visible'] == '' and record['visible_date'] == '2026-10-28'
        assert record['time_basis'] == '公告日早于研究日'
        assert all(kind not in str(r['gaps']) for r in candidates)
        assert 'visible_date' not in rows[PEER][kind]
    assert 'visible_date' not in rows[PEER]['行情']
    assert rows[PEER]['全天净额']['visible'] == DAY+'T15:04:00+08:00'
    assert rows[PEER]['经营']['visible'] == '2026-10-28T18:00:00+08:00'
    assert rows[PEER]['归母利润非正']['stance'] == '反对' and rows[PEER]['归母利润非正']['fact'] == 0


@pytest.mark.parametrize('published,available,expected', [
    (DAY, None, ''),
    (DAY, DAY+'T08:03:00Z', DAY+'T16:03:00+08:00'),
    ('2026-12-16', DAY+'T10:00:00Z', DAY+'T18:00:00+08:00'),
    ('2026-12-16', DAY+'T16:00:00Z', ''),
    ('2026-12-16', '2026-12-15T23:59:59+08:00', ''),
    ('2026-12-16', '2026-12-16T18:00', ''),
    ('2026-12-18', None, None),
    ('2026-11-31', None, None),
])
def test_disclosure_never_downgrades_explicit_time_or_uses_future_date(archive, published, available, expected):
    company = dict(published=published, available_at=available, profit=1, yoy=1, ocf=2, source='新浪')
    feed = dict(day=DAY, updated=DAY+'T17:00+08:00', reports={PEER: company}, quotes={}, news={}, funds={})
    (paths.DATA/'decision').mkdir()
    (paths.DATA/'decision'/f'{DAY}.json').write_text(json.dumps(feed), encoding='utf8')
    row = next(r for r in scout.build(DAY)['research']['candidates'] if r['code'] == PEER)
    sources_by_kind = {s['kind']: s for s in row['sources']}
    if expected is None:
        assert '经营' not in sources_by_kind and '经营' not in row['evidence']
        return
    record = sources_by_kind['经营']
    assert record['visible'] == expected and 'visible_date' not in record
    assert record['required'] and ('经营' in str(row['gaps'])) == (expected == '')


@pytest.mark.parametrize('label,provider,stamp', [
    ('东财（腾讯补 1 只）', '', DAY+'T15:00:02+08:00'),
    (sources.MIXED_SINA_SOURCE, '未知', DAY+'T15:00:02+08:00'),
    ('东财', '腾讯', DAY+'T15:00:02+08:00'),
    ('东财', '东财', '2026-12-16T15:01:00+08:00'),
    ('东财', '东财', '2026-12-18T15:01:00+08:00'),
    ('东财', '东财', DAY+'T14:59:59+08:00'),
    ('东财', '东财', ''),
])
def test_unverified_quote_clock_is_not_given_to_candidate_or_holding(archive, label, provider, stamp):
    frame = pd.read_csv(archive/'market.csv')
    frame.assign(quote_source=provider, available_at=stamp, collected_at=DAY+'T16:00:00+08:00').to_csv(
        archive/'market.csv', index=False)
    (archive/'source.txt').write_text(label, encoding='utf8')
    scan = scout.build(DAY)
    assert all(not {'available_at', 'quote_source'} & scan['universe'][c].keys() for c in [LEADER, PEER])
    row = next(r for r in scan['research']['candidates'] if r['code'] == PEER)
    assert next(r['visible'] for r in row['sources'] if r['kind'] == '行情') == ''


def test_same_flow_vendor_different_quote_sources_and_legacy_noon(archive):
    noon = pd.read_csv(archive/'midday.csv').drop(columns='close')
    noon.loc[noon.code.eq(PEER), ['pct','net_main']] = [-2, -120]
    noon.to_csv(archive/'midday.csv', index=False)
    (archive/'source.txt').write_text(sources.EM_SINA_SOURCE, encoding='utf8')
    (archive/'midday_source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    (archive/'summary.json').write_text(json.dumps(dict(day=DAY, zt=1, flow_source='新浪')), encoding='utf8')
    assert scout.build(DAY)['universe'][PEER]['pm'] is None
    (archive/'source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    row = next(r for r in scout.build(DAY)['research']['candidates'] if r['code'] == PEER)
    assert row['evidence']['资金与价格'] == dict(per_minute=1, share=.03, reaction=pytest.approx(1/98))
    assert {s['source_id'] for s in row['sources']} == {'腾讯', '新浪'}


def test_unknown_history_and_ineligible_picks(archive):
    report = scout.build(DAY)
    assert [(c['code'], c['group']) for c in report['candidates']] == [(PEER, '首板')]
    assert '日线缺档' in ''.join(report['gaps'])
    assert '四榜与收盘行情' in ''.join(report['gaps'])
    assert '同行对比不足' in report['candidates'][0]['risk']


def test_missing_session_or_inconsistent_close_cannot_create_trend(archive):
    bars = _bars()
    bars.loc[bars.code.eq(PEER) & bars.date.eq(DAY), 'close'] = 11
    bars[bars.date != '2026-12-16'].to_csv(paths.DATA/'bars.csv.gz', index=False)
    report = scout.build(DAY)
    assert [r['group'] for r in report['candidates']] == ['首板']
    assert '收盘价不符' in ''.join(report['gaps'])
    assert '60日连续对照 0 只' in report['coverage']


@pytest.mark.parametrize('problem', ['异源', '无日期', '校验失败', '成交额倒退'])
def test_no_invented_afternoon_flow(archive, problem):
    noon = archive/'midday.csv'
    frame = pd.read_csv(noon)
    if problem == '异源':
        (archive/'midday_source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    elif problem == '无日期':
        frame.drop(columns='trade_date').to_csv(noon, index=False)
    elif problem == '校验失败':
        noon.with_suffix('.sha256').write_text('wrong', encoding='utf8')
    else:
        frame.loc[frame.code.eq(PEER), 'amount'] = 15000
        frame.to_csv(noon, index=False)
    report = scout.build(DAY)
    row = report['candidates'][0]
    assert '午后资金待核' in row['risk'] and '全天净额为零' in row['reason']
    assert any('午后' in issue for issue in report['gaps'])


def test_industry_and_brief_cannot_use_future_records(archive):
    market = pd.read_csv(archive/'market.csv')
    market.drop(columns='industry').to_csv(archive/'market.csv', index=False)
    for day, label in [('2026-12-15', '旧行业'), ('2026-12-18', '未来行业')]:
        folder = paths.day_dir(day)
        folder.mkdir()
        (folder/'summary.json').write_text(json.dumps(dict(day=day)), encoding='utf8')
        market.assign(industry=label, trade_date=day).to_csv(folder/'market.csv', index=False)
    brief = paths.DATA/'brief'
    brief.mkdir()
    groups = dict(short=[], pull=[], trend=[], value=[LEADER])
    (brief/f'{DAY}.json').write_text(json.dumps(dict(day='2026-12-18', groups=groups)), encoding='utf8')
    report = scout.build(DAY)
    assert [g['name'] for g in report['industries']] == ['旧行业']
    assert '2026-12-15' in ''.join(report['gaps'])
    assert [r['group'] for r in report['candidates']] == ['首板']


@pytest.mark.parametrize('problem', ['缺收盘档', '日期不符', '摘要不符', '部分行情'])
def test_incomplete_day_never_rolls_back(archive, problem):
    market = archive/'market.csv'
    if problem == '缺收盘档':
        market.rename(archive/'unused.csv')
    elif problem == '日期不符':
        pd.read_csv(market).assign(trade_date='2026-12-16').to_csv(market, index=False)
    else:
        summary = dict(day=DAY, partial_snapshot=True) if problem == '部分行情' else dict(day='2026-12-16')
        (archive/'summary.json').write_text(json.dumps(summary), encoding='utf8')
    report = scout.build(DAY)
    assert report['candidates'] == report['industries'] == []
    assert '午间档' in ''.join(report['gaps'])
    assert '未完成' in report['coverage']


@pytest.fixture
def sealed(archive, monkeypatch):
    clock = [datetime.fromisoformat(DAY+'T20:30:00+08:00')]
    monkeypatch.setattr(store, '_now', lambda: clock[0])
    _bars().to_csv(paths.DATA/'bars.csv.gz', index=False)
    (archive/'picks.csv').write_text('code,list,close\nsz000001,first,10\n', encoding='utf8')
    plan = paths.DATA/'decision/D1/plans/2026-12-18.json'
    plan.parent.mkdir(parents=True)
    row = dict(code=LEADER, name='甲', close=1200, why=['利润增长'], against=['回款慢'], caution=[], missing=[],
               held='不应送出', reason='不应送出')
    plan.write_text(json.dumps(dict(day=DAY, target='2026-12-18', sealed=DAY+'T20:00:00+08:00', rows=[row])))
    model = {'model': '甲模型'}
    monkeypatch.setattr(store.ai_relay, 'settings', lambda: model)
    answer = dict(finding='待观察', counter='回款慢', verify='核对现金流', quote='利润增长', verdict='继续研究')

    def respond(instruction, payload):
        assert '不应送出' not in json.dumps(payload, ensure_ascii=False)
        assert '待观察' not in json.dumps(payload, ensure_ascii=False)
        return {k: payload[k] for k in ('day', 'code', 'version')} | answer

    monkeypatch.setattr(store.ai_relay, 'ask', respond)
    return clock, model, answer, plan, store.freeze(DAY, 'seal')


def test_retrospective_without_d1_uses_only_unchanged_replay(sealed):
    from ashare import scout_review

    clock, _, _, plan, _ = sealed
    with pytest.raises(ValueError):
        scout_review.packet(DAY, PEER)
    clock[0] += timedelta(days=1)
    version = store.freeze(DAY, 'replay')
    data = scout_review.packet(DAY, PEER)
    assert data['file'] == f'scout/{DAY}/{version}/scan.json'
    assert data['name'] == '乙' and 'D1 未覆盖' in data['facts'][0]
    assert '不应送出' not in str(data)
    assert scout_review.packet(DAY, LEADER)['file'] == plan.name
    plan.write_bytes(plan.read_bytes()+b' ')
    with pytest.raises(ValueError):
        scout_review.packet(DAY, PEER)


def test_authorized_research_without_relay(sealed, monkeypatch, tmp_path):
    clock, _, _, _, version = sealed
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    for flag in ('formal', 'private_jobs', 'research_jobs'):
        (tmp_path / f'{flag}_enabled').touch()
    monkeypatch.setattr(store.ai_relay, 'settings', lambda: pytest.fail('未授权读取模型配置'))
    monkeypatch.setattr(store.ai_relay, 'ask', lambda *args: pytest.fail('未授权模型调用'))
    for role in ('study', 'review'):
        with pytest.raises(ValueError, match='外部模型'):
            store.run(DAY, version, LEADER, role)
    with pytest.raises(ValueError, match='选股日之后'):
        store.run(DAY, version, LEADER, 'missed')
    clock[0] += timedelta(days=1)
    with pytest.raises(ValueError, match='往日'):
        store.freeze(DAY, 'seal')
    replay = store.freeze(DAY, 'replay')
    assert store.run(DAY, replay, LEADER, 'missed') == '已登记错过'


def test_independent_checks_require_verified_bound_receipts(sealed):
    clock, model, answer, plan, version = sealed

    def read():
        return store.results(store.load(DAY, version), clock[0].date())['states'][LEADER]

    store.run(DAY, version, LEADER, 'study')
    assert read()['studied'] and not read()['ready']
    store.run(DAY, version, LEADER, 'review')
    assert read()['reviewed'] and not read()['independent'] and not read()['ready']
    model['model'] = '乙模型'
    for key, wrong in [('quote', '无对应证据'), ('day', '2026-12-18'), ('counter', '')]:
        original = answer.get(key)
        answer[key] = wrong
        store.run(DAY, version, LEADER, 'review')
        assert not read()['ready']
        if original is None:
            del answer[key]
        else:
            answer[key] = original
    store.run(DAY, version, LEADER, 'review')
    assert read()['ready'] and len(read()['history']) == 6
    answer['verdict'] = '存疑'
    store.run(DAY, version, LEADER, 'review')
    assert not read()['ready']
    plan.write_text('{}')
    assert '原件或回执待核' in read()['reasons']
    assert read()['history'][0]['packet']['company']['why'] == ['利润增长']
    with pytest.raises(ValueError, match='变动'):
        store.run(DAY, version, LEADER, 'study')


def test_versions_replay_missed_and_tampering(sealed):
    clock, model, answer, plan, version = sealed
    original = paths.DATA/'scout'/DAY/version
    store.run(DAY, version, LEADER, 'study')
    event, = original.glob('event-*.json')
    event.write_bytes(event.read_bytes().replace(b'study', b'review'))
    assert store.results(store.load(DAY, version), clock[0].date())['invalid'] == 1
    clock[0] = clock[0].replace(hour=21, minute=38)
    with pytest.raises(ValueError, match='21:38'):
        store.freeze(DAY, 'seal')
    clock[0] += timedelta(days=2)
    with pytest.raises(ValueError, match='往日'):
        store.run(DAY, version, LEADER, 'study')
    with pytest.raises(ValueError, match='往日'):
        store.freeze(DAY, 'seal')
    other = store.freeze(DAY, 'replay')
    assert other != version
    store.run(DAY, other, LEADER, 'study')
    model['model'] = '乙模型'
    store.run(DAY, other, LEADER, 'review')
    store.run(DAY, other, LEADER, 'missed')
    archive = store.load(DAY, other)
    checked = store.results(archive, clock[0].date())
    assert checked['states'][LEADER]['independent'] and not checked['states'][LEADER]['ready']
    assert LEADER in checked['missed'] and not store.results(archive, date.fromisoformat(DAY))['missed']
    (original/'scan.json').write_bytes((original/'scan.json').read_bytes()+b' ')
    with pytest.raises(ValueError, match='摘要'):
        store.load(DAY, version)


def test_source_conflict_and_late_model(sealed, monkeypatch):
    clock, model, answer, plan, version = sealed
    plan.write_bytes(plan.read_bytes().replace(b'1200', b'1201'))
    current = store.freeze(DAY, 'seal')
    data = store.load(DAY, current)
    assert '冲突' in store.packet(data, LEADER)['gaps'][0]
    respond = store.ai_relay.ask

    def delay(*args):
        clock[0] = clock[0].replace(hour=22)
        return respond(*args)

    monkeypatch.setattr(store.ai_relay, 'ask', delay)
    assert store.run(DAY, current, LEADER, 'study') == '过时返回'
    assert not store.results(data, clock[0].date())['states'][LEADER]['studied']


def test_research_page_keeps_each_version_and_its_receipts(sealed, monkeypatch):
    from ashare import web_research

    clock, model, answer, plan, version = sealed
    store.run(DAY, version, LEADER, 'study')
    model['model'] = '乙模型'
    store.run(DAY, version, LEADER, 'review')
    clock[0] += timedelta(minutes=1)
    second = store.freeze(DAY, 'seal')

    def fail(*args):
        raise ValueError('不展示运行环境中的错误详情')

    monkeypatch.setattr(store.ai_relay, 'ask', fail)
    store.run(DAY, second, LEADER, 'study')
    days = web_research.build(clock[0].date())
    item = days[DAY]
    first, later = item['scout'], item['older'][0]
    assert first['version'] == version and later['version'] == second
    assert first['states'][LEADER]['ready'] and not later['states'][LEADER]['studied']
    assert later['states'][LEADER]['history'][0]['status'] == '模型调用失败'
    assert '不展示运行环境' not in web_research.page(days)
    assert not item['runs'] and not item['reviews']
    assert first['tracking']['stocks'][LEADER][0].endswith('未到期')
    file = paths.DATA/'scout'/DAY/version/'scan.json'
    file.write_bytes(file.read_bytes()+b' ')
    item = web_research.build(clock[0].date())[DAY]
    assert item['rejected'] == 1 and item['scout']['version'] == second and not item['older']
