import json

from ashare import daily, live, messages, minute, paths, radar
from test_minute import A, B, archive, at, quote
from test_radar import seed
from test_sources import qq


def test_capture_inbox_and_private_previews(archive, qq):
    seed()
    for hm, price in [('09:30',10.2), ('09:31',10.3), ('09:32',10), ('09:33',10.2), ('09:36',10.3)]:
        qq[0].extend([(200, quote(A, hm, price=price, vol=160, preclose=10)),
                      (200, quote(B, hm, name='乙', price=price, vol=160, preclose=10))])
        minute.capture(clock=lambda: at(hm))
    page = paths.REPORTS/'消息中心.html'
    before = page.read_bytes()
    assert '已留档' in minute.capture(clock=lambda: at('09:36')) and page.read_bytes() == before
    assert '消息中心.html' in (paths.REPORTS/'盘中跟踪.html').read_text('utf8')
    assert '消息中心.html' not in live.page(online=True) and '消息中心' not in daily._pages()
    data = json.loads((archive/'radar.json').read_bytes())
    result = messages.build(data)
    assert len({r['key'] for r in result['rows']}) == len(result['rows']) == 10
    assert [(r['at'], r['tags'], r['current']) for r in result['rows'] if r.get('code') == B] == [
        ('09:36:08', ['重观'], [4,7]), ('09:33:08', ['机会'], []),
        ('09:32:08', ['风险'], []), ('09:30:08', ['机会'], [])]
    gaps = [r for r in result['rows'] if 'reason' in r]
    assert all(r['slots'] == 2 and r['end'] == '09:35' for r in gaps)
    preview = messages.previews(result)
    assert [p['time'] for p in preview] == ['09:34','09:33','09:32','09:30']
    assert preview[2] == {'id':'2026-12-11/09:32', 'time':'09:32', 'text':'风险有变化，请到消息中心核对。'}
    assert preview == messages.previews(messages.build(data))
    history = messages.payload([data])['days'][0]['previews']
    assert [(p['time'],p['active']) for p in history] == [
        ('09:34',['缺数']), ('09:33',[]), ('09:32',['风险']), ('09:30',[])]
    assert not any(k in json.dumps(preview,ensure_ascii=False) for k in (A,B,'甲','乙','10.20','固定','轮巡'))
    other = messages.build({**data,'day':'2026-12-14'})
    assert {r['key'] for r in other['rows']}.isdisjoint(r['key'] for r in result['rows'])


def test_observation_interruption_is_not_failure(archive, qq):
    seed()
    for hm in minute.SLOTS[:3]:
        text = quote(B,hm,price=10.2,preclose=10,vol=160)
        qq[0].extend([(200,quote(A,hm,preclose=10)), (200,text*2 if hm=='09:31' else text)])
        minute.capture(clock=lambda: at(hm))
    data = json.loads((archive/'radar.json').read_bytes())
    assert data['gaps'] == [['09:31','轮巡',{'回包重码':1}]]
    result = messages.build(data)
    assert [r['tags'] for r in result['rows'] if r.get('code') == B] == [['重观'],['缺数'],['机会']]
    assert [p['time'] for p in messages.previews(result)] == ['09:31','09:30']
    assert result['sampled'] == result['usable'] == 2
    assert not any(r.get('current') for r in messages.build({**data,'through':'13:00'})['rows'])
