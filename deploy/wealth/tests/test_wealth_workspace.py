from datetime import datetime
import json

import pytest

from ashare import wealth_assistant, wealth_service
from ashare.wealth_service import _desk_tape


def test_auction_and_late_pulse_follow_visible_second(tmp_path):
    from ashare import evo_store, wechat_brief
    root = tmp_path/'data'
    (tmp_path/'unified_enabled').touch()
    day,code='2026-12-31','sh600519'
    def at(hms):
        return datetime.fromisoformat(day+'T'+hms+'+08:00')
    def seal(hms,phase):
        now=at(hms)
        row=dict(day=day,at=now.isoformat(),prior='2026-12-30',phase=phase,plan='缺资料',ranked=[],
                 watch={code:dict(tier='auction',price=1567.9)},holdings={},sectors=[],covered=1,universe=2,gaps=[],research='缺资料')
        row['id']=evo_store.digest(row)
        evo_store.seal(root/'session-review'/day/f'{now:%H%M}.json',row)
        return row['id']
    auction=seal('09:27:02','竞价揭晓')
    tail=seal('14:29:32','尾盘')
    new=seal('14:30:33','尾盘')
    for hms,version in [('09:29:01',auction),('14:30:01',tail),('14:30:33',new)]:
        tape=_desk_tape(root,[code],'2026-12-30',at(hms))
        assert tape['day']==day and tape['pulse']==version==wechat_brief.scheduled(root,at(hms))[0]
        assert list(tape['routine'])==['08:30','09:29','11:35','14:30','16:30','22:00']
        if version==auction:
            assert tape['phase']=='竞价揭晓' and tape['auction'][code]['price']==1567.9 and not tape['rows'][code]
        else:
            assert tape['phase']=='尾盘' and not tape['auction']


def test_verified_samples_only(tmp_path):
    day = '2026-12-24'
    folder = tmp_path/'minute'/day/'slots'
    folder.mkdir(parents=True)
    for n, hm in enumerate(['11:26','11:27','11:29','11:30','13:00','13:01','13:02','13:03'], 1):
        key = hm.replace(':', '')
        row = dict(price=10, preclose=9.8, amount=1000*n, volume=n, issues=[], suspended=hm=='13:01',
                   quote_at='20261224'+key+'01', collected_at=day+'T'+hm+':03+08:00')
        (folder/(key+'.json')).write_text(json.dumps(dict(day=day, minute=hm, rows={'sh600000':row})))
    result = _desk_tape(tmp_path, ['sh600000','bj920001'], '2026-12-23', datetime.fromisoformat(day+'T13:02:02+08:00'))
    assert result['refs'] == {'sh600000':9.8}
    assert result['rows']['bj920001'] == []
    assert [(r[0],r[3]) for r in result['rows']['sh600000']] == [(116,None),(117,1),(119,None),(120,1),(121,None)]
    assert result['rows']['sh600000'][-1] == [121,'13:00',10,None,5,5000]


@pytest.mark.parametrize('at,phase,day', [('24T08:35','盘前','23'), ('24T12:30','午间','24'),
                                          ('24T15:00','收盘','24'), ('27T10:00','休市','23')])
def test_clock(tmp_path, at, phase, day):
    result = _desk_tape(tmp_path, [], '2026-12-23', datetime.fromisoformat('2026-12-'+at+':00+08:00'))
    assert (result['phase'], result['day']) == (phase, '2026-12-'+day)
    assert bool(result['routine']) == (phase != '休市')


@pytest.mark.parametrize('codes', [['sh600000']*13, ['xx000001'], 'sh600000'])
def test_reject_bad_list(tmp_path, codes):
    with pytest.raises(ValueError):
        _desk_tape(tmp_path, codes, '2026-12-23', datetime.now())


def test_desk_public_projection_and_receipt(monkeypatch):
    now = datetime.fromisoformat('2026-12-24T14:32:00+08:00')
    data = dict(marketDay='2026-12-23', summary={'sh600000':['名称','行业',1.2,350000]}, cash=90123)
    tape = dict(day='2026-12-24', phase='盘中', rows={'sh600000':[[130,'13:10',10,None,30,30000]]}, refs={})
    def ask(reviewer, instruction, packet, *, timeout, receipt):
        assert reviewer == 'Cedar'
        assert '反证' in instruction
        assert packet == {'收盘简报':{'日期':'2026-12-23','涨跌幅百分比':1.2,'净额元':350000},
                          '腾讯分时':{'日期':'2026-12-24','起点':'13:10','截至':'13:10','采样数':1,
                                    '首价':10,'最低':10,'最高':10,'末价':10,'昨收':None,'累计成交手':30,'累计成交元':30000}}
        receipt.update(returned='sample',cost_fen=0,total_tokens=123,trace=dict(response_sha256='a'*64))
        return {'解读':'采样价为10元。','局限':'只有一个点。'}
    monkeypatch.setattr(wealth_assistant.ai_relay, 'ask_decision', ask)
    result = wealth_assistant.desk_reading(data,tape,'sh600000','flow/limits',now)
    assert '非实时' in result['source'] and '13:10' in result['source'] and '只有一个点' in result['text']
    assert result['receipt']['cost_fen'] == 0 and result['receipt']['actual_model'] is None
    assert result['receipt']['digest'] == 'a'*64
    def broken(*args, **kwargs):
        raise ValueError('不得回显内部错误')
    monkeypatch.setattr(wealth_assistant.ai_relay, 'ask_decision', broken)
    failed = wealth_assistant.desk_reading(data,tape,'sh600000','trend',now)
    assert '暂不可用' in failed['error'] and '内部错误' not in str(failed) and failed['receipt']['cost_fen'] is None
    data['marketDay'] = '2026-12-24'
    tape['rows']['sh600000'] = []
    for topic in ('trend','flow','volume'):
        missing = wealth_assistant.desk_reading(data,tape,'sh600000',topic,now)
        assert '缺少' in missing['error'] and 'receipt' not in missing
    with pytest.raises(ValueError):
        wealth_assistant.desk_reading(data,tape,'sh600000','flow/原问',now)


@pytest.mark.parametrize('private,book,readonly,enabled', [(False,False,False,True),(True,False,False,True),
                                                         (True,True,True,True),(True,True,False,False),
                                                         (True,True,False,True)])
def test_desk_requires_live_permission(tmp_path, private, book, readonly, enabled):
    from http.client import HTTPConnection
    from threading import Thread
    from urllib.parse import urlsplit
    (tmp_path/'office.json').write_text(json.dumps(dict(cards=[dict(account='sample-office')],
        media=[],summary={},gaps=0,unanswered=0,marketDay='2026-12-23')))
    for name in ('formal','independent','personal_book','relay'):
        (tmp_path/f'{name}_enabled').touch()
    with wealth_service.local_server(tmp_path,tmp_path/'state.json',private=private,
            personal_data=tmp_path/'data' if book else None,market_only=readonly,desk_ai=enabled) as server:
        worker = Thread(target=server.serve_forever,args=(0.02,))
        worker.start()
        try:
            client = HTTPConnection(server.host, timeout=5)
            client.request('GET',urlsplit(server.start_url).path)
            cookie = client.getresponse().getheader('Set-Cookie').split(';')[0]
            def post(**fields):
                client.request('POST','/office',json.dumps(dict(op='desk-reading',code='sh600000',topic='trend',
                               day='2000-01-01',phase='盘中',marketDay='2026-12-23',**fields)),
                               {'Origin':'http://'+server.host,'Cookie':cookie,'Content-Type':'application/json'})
                response = client.getresponse()
                return response.status,response.read().decode()
            if book and enabled:
                (tmp_path/'personal_book_enabled').unlink()
                assert '已更新' in post()[1]
                assert post(question='原问')[0] == 400
                (tmp_path/'relay_enabled').unlink()
                assert post()[0] == 403
            else:
                assert post()[0] == 403
        finally:
            server.shutdown()
            worker.join()
