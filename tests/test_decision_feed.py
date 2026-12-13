import json

import pytest
import requests

from ashare import decision_feed as feed


DAY = '2026-12-11'
CODE = 'sh600356'


def test_backup_snapshot_and_isolation(tmp_path, monkeypatch):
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
