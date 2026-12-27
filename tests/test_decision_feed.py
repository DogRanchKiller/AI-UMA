import hashlib
import json
from datetime import datetime

import pytest
import requests

from ashare import decision_feed as feed, strategy_review, daily, discover


DAY = '2026-12-11'
CODE = 'sh600356'


def test_trial_requires_matching_source_and_complete_added_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(feed.paths, 'DATA', tmp_path)
    base = tmp_path/'decision'/f'{DAY}.json'
    trial = base.parent/'trials'/base.name
    daily._write_text(json.dumps(dict(day=DAY, updated=DAY+'T20:49')), base)
    packet = dict(day=DAY, updated='2026-12-14T19:00', srcHash=hashlib.sha256(base.read_bytes()).hexdigest(),
                  reports={CODE: {}}, quotes={CODE: {}}, news={CODE: dict(rows=[])})
    for delta in ({'quotes': {}}, {'reports': {CODE: None}}, {'news': [CODE]}, {'updated': None}):
        daily._write_text(json.dumps(packet | delta), trial)
        assert feed.trial_feed(DAY, {CODE}) is None
    daily._write_text(json.dumps(packet), trial)
    assert feed.trial_feed(DAY, {CODE}) == packet
    assert feed.trial_feed(DAY, {CODE, 'sh600001'}) is None
    base.write_bytes(base.read_bytes() + b' ')
    assert feed.trial_feed(DAY, {CODE}) is None


def test_late_nav_preserves_history_and_supplements_only_missing_dates(monkeypatch):
    prior = '2026-12-10'
    def source(url, *a, **kw):
        if 'ifzq' in url:
            return {'data':{'sh510300':{'day':[[prior,4,4.1],[DAY,4.1,4.2]]}}}
        if 'sina' in url:
            return {'result':{'data':{'data':[dict(fbrq=prior,jjjz=4.09)]}}}
        if '10jqka' in url:
            return {'data':[dict(code='510300',enddate=DAY,net=4.19)]}
        return {'data':[dict(tradeDate='20261210',indexCode='H00300',close=6000)]}
    monkeypatch.setattr(feed.net,'get_json',source)
    result = feed._fund(dict(code='sh510300',benchmark='H00300'),prior,DAY,lambda label,fn:fn())
    assert result[prior] == [4.1,4.09,6000,'腾讯','新浪']
    assert result[DAY] == [4.2,4.19,None,'腾讯','同花顺']


class Clock(datetime):
    stamp = DAY+'T20:50'

    @classmethod
    def now(cls, tz=None):
        return datetime.fromisoformat(cls.stamp).replace(tzinfo=tz)


def test_backup_snapshot_and_isolation(tmp_path, monkeypatch):
    monkeypatch.setattr(feed, 'datetime', Clock)
    monkeypatch.setattr(feed.paths, 'DATA', tmp_path)
    monkeypatch.setattr(feed.time, 'sleep', lambda _: None)
    monkeypatch.setattr(feed.sources, 'qq_lines', lambda _: [(CODE, [''] * 20)])
    monkeypatch.setattr(feed.allocation, 'build', lambda d: {'funds': [{'code': 'sh510300', 'benchmark': 'H00300 全收益'}]})
    def backup(url, params=None, **kw):
        if 'datacenter-web' in url:
            return {'result': {'data': [dict(SECURITY_CODE='600356', REPORTDATE='2026-09-30', NOTICE_DATE='2026-10-30',
                                              UPDATE_DATE='2026-10-30', PARENT_NETPROFIT=123, TOTAL_OPERATE_INCOME=240,
                                              WEIGHTAVG_ROE=1, BPS=10, SJLTZ=2, BASIC_EPS=.4, MGJYXJJE=None)]}}
        if 'np-anotice' in url:
            return {'success': 1, 'data': {'total_hits': 1, 'list': [dict(title='公告', codes=[{'stock_code':'600356'}],
                notice_date=DAY, art_code='AN123')]}}
        if 'getKLineData' in url:
            return [{'day': DAY, 'close': '4.067'}]
        if '10jqka' in url:
            return {'data': [dict(code='510300', enddate=DAY, net='4.0640')]}
        raise requests.ConnectionError('模拟断网')

    monkeypatch.setattr(feed.net, 'get_json', backup)
    data = dict(desk=dict(day=DAY, stocks={CODE: dict(close=12.22)}), market={DAY: dict(lists={CODE:'首板'})})
    feed.refresh(data, lambda _: None)
    result = feed.read(DAY)
    assert result['news'][CODE]['source'] == '东财'
    assert result['news'][CODE]['rows'][0]['title'] == '公告'
    assert result['reports'][CODE]['profit'] == 123
    assert feed.multiples(12.22, {}, result['reports'][CODE]) == {'pb': 1.22, 'pbSource': '东财财报估算'}
    assert result['funds']['sh510300'][DAY] == [4.067, 4.064, None, '新浪', '同花顺']
    next_day = feed.read('2026-12-14')
    assert not next_day['news'] and not next_day['reports'] and not next_day['quotes']
    funds = {'day': '2026-12-14', 'funds': [{'code':'sh510300', 'rows':[['2026-12-10', 4.093, 4.0932, 6014]]}]}
    feed.extend_funds(funds, next_day['funds'])
    assert funds['funds'][0]['rows'][-1] == [DAY, 4.067, 4.064, None]
    assert funds['funds'][0]['navSource'] == '同花顺'
    def down(*args, **kwargs):
        raise requests.ConnectionError('双源断网')
    monkeypatch.setattr(feed.net, 'get_json', down)
    feed.refresh(data, lambda _: None)
    assert feed.read(DAY)['news'] == result['news']
    path = tmp_path / 'decision' / (DAY + '.json')
    path.write_text(json.dumps(dict(result, day='2026-12-14')), encoding='utf-8')
    assert not feed.read(DAY)['reports']


def test_late_feed_and_repeated_sealed_run_preserve_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(feed.paths, 'DATA', tmp_path)
    monkeypatch.setattr(feed, 'datetime', Clock)
    monkeypatch.setattr(feed.allocation, 'build', lambda day: {'funds':[]})
    monkeypatch.setattr(feed.net, 'get_json', lambda *a,**kw:{'stockList':[]})
    data = dict(desk=dict(day=DAY,stocks={}),market={DAY:dict(lists={})},dates=[DAY])
    log=[]
    batch=feed.refresh(data,log.append)
    plan=dict(day=DAY,rows=[],sealed=DAY+'T20:51',dataTime=batch['updated'])
    folder=tmp_path/'decision'
    path=folder/'D1/plans/2026-12-14.json'
    daily._write_text(json.dumps(plan),path)
    study=dict(autoResearch=dict(day=DAY,source=batch['updated'],groups={'观察':['原始']}),fallback=False,simulation=dict(plan=plan))
    strategy_review.save(study)
    before={p:p.read_bytes() for p in [folder/f'{DAY}.json',folder/f'research/{DAY}.json',path]}
    for stamp in (DAY+'T21:15','2026-12-14T21:18'):
        monkeypatch.setattr(Clock,'stamp',stamp)
        assert feed.refresh(data,log.append) is None
        study['autoResearch']['groups']={}
        strategy_review.save(study)
    assert {p:p.read_bytes() for p in before}==before
    assert {json.loads(p.read_bytes())['updated'] for p in (folder/'supplements'/DAY).glob('*.json')}=={DAY+'T21:15','2026-12-14T21:18'}
    monkeypatch.setattr(daily, 'log', log.append)
    monkeypatch.setattr(daily, 'load_info', lambda:None)
    monkeypatch.setattr(discover, 'build', lambda _:data)
    monkeypatch.setattr(feed.sys, 'argv', ['decision_feed'])
    monkeypatch.setattr(feed, 'refresh', lambda *_:pytest.fail('无今日行情不能重采历史'))
    with pytest.raises(ValueError,match='跳过旧日'):
        feed.main()


def test_independent_feed_seals_once_and_respects_deadline(tmp_path, monkeypatch):
    from ashare import scout_archive as store
    monkeypatch.setattr(feed.paths, 'HOME', tmp_path)
    monkeypatch.setattr(feed.paths, 'DATA', tmp_path/'data')
    monkeypatch.setattr(feed.paths, 'DAILY', tmp_path/'data/daily')
    monkeypatch.setattr(store, '_now', lambda: datetime.fromisoformat(DAY+'T20:55:00+08:00'))
    monkeypatch.setattr(store.scout, 'build', lambda day: dict(day=day, universe={'sh600000': {}}))
    feed._seal_scan(DAY, print)
    assert not (tmp_path/'data/scout').exists()
    for key in ('private_jobs', 'formal', 'research_jobs'):
        (tmp_path/f'{key}_enabled').touch()
    feed._seal_scan(DAY, print)
    monkeypatch.setattr(store, '_now', lambda: datetime.fromisoformat(DAY+'T20:56:00+08:00'))
    feed._seal_scan(DAY, print)
    original, = (tmp_path/'data/scout'/DAY).glob('*/scan.json')
    assert store.load(DAY, original.parent.name)['mode'] == 'seal'
    monkeypatch.setattr(store, '_now', lambda: datetime.fromisoformat('2026-12-14T21:38:00+08:00'))
    with pytest.raises(ValueError, match='21:38'):
        feed._seal_scan('2026-12-14', print)


def test_wrong_codes_and_partial_bulletins(monkeypatch):
    rows = [dict(secCode='600356', adjunctUrl='finalpage/2026-12-11/122.PDF', announcementTitle='权益分派')]
    pages = [dict(totalAnnouncement=2, hasMore=True, announcements=rows),
             dict(totalAnnouncement=2, hasMore=False, announcements=[dict(rows[0], adjunctUrl='finalpage/2026-12-11/123.PDF')])]
    def post(self, url, data, timeout):
        r = requests.Response()
        r.status_code = 200
        r._content = json.dumps(pages[data['pageNum']-1]).encode()
        return r
    monkeypatch.setattr(requests.Session, 'post', post)
    monkeypatch.setattr(feed.time, 'sleep', lambda _: None)
    args = ([CODE], '2026-12-05', DAY, {'600356': 'test'})
    assert len(feed._announcements(*args)[CODE]['rows']) == 2
    pages[0]['hasMore'] = False
    with pytest.raises(ValueError, match='未取全'):
        feed._announcements(*args)
    pages[0]['totalAnnouncement'] = 1
    rows[0]['secCode'] = '300923'
    with pytest.raises(KeyError):
        feed._announcements(*args)


def test_report_visibility_and_valuation(monkeypatch):
    def report(stamp, eps):
        return {'rCurrency': 'CNY', 'publish_date': stamp, 'data': [
            dict(item_field='PARENETP', item_value='150', item_tongbi=0.01513),
            dict(item_field='EPSBASIC', item_value=eps), dict(item_field='NAPS', item_value=9.45)]}
    history = {'20260930': report('20261212', 100), '20260630': report('20260830', .3),
               '20251231': report('20260331', .6), '20250630': report('20250830', .2)}
    monkeypatch.setattr(feed.net, 'get_json', lambda *a, **kw: {'result': {'status': {'code':0}, 'data': {'report_list':history}}})
    r = feed._sina_report(CODE, DAY)
    assert r['period'] == '2026-06-30' and r['yoy'] == 1.513
    assert feed.multiples(14, {'pb': 1.5}, r) == {'pe':20, 'peSource':'新浪财报估算', 'pb':1.5, 'pbSource':'腾讯'}
    fields = [''] * 47
    fields[2], fields[3], fields[30], fields[39] = '600356', '14', '20261210150000', '21.45'
    monkeypatch.setattr(feed.sources, 'qq_lines', lambda codes: [(CODE, fields)])
    assert not feed._quotes([CODE], {CODE: {'close':14}}, DAY)
    fields[30] = '20261211150000'
    assert not feed._quotes([CODE], {CODE: {'close':13}}, DAY)
