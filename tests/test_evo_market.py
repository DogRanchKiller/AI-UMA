import json
from hashlib import sha256

import pytest

from ashare import evo_market, paths, scout_archive


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    return tmp_path


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding='utf-8')


def _close(day, changes=(10, 10, -1, -2), **extra):
    folder = paths.DAILY / day
    _write(folder/'summary.json', dict(day=day, up=2, down=2, zt=2, zb=1, dt=0, mood='一般', **extra))
    _write(folder/'market.csv', 'code,name,close,pct,trade_date,industry,amount,net_main\n' + ''.join(
        f'sh60000{i},{name},10,{pct},{day},银行,100,2\n' for i, (name, pct) in enumerate(zip('甲乙丙丁', changes))))
    _write(folder/'zt.csv', 'code,boards,breaks\nsh600000,1,0\nsh600001,1,2\n')
    _write(folder/'picks.csv', 'code,name,close,list\nsh600000,甲,10,first\nsh600001,乙,10,first\n')
    return folder


def test_partial_and_future_do_not_supply_a_close(data):
    _close('2026-12-17', partial_snapshot=True)
    _close('2026-12-18')
    result = evo_market.analyze('2026-12-17')
    assert result['day'] is None and result['gaps'] and not result['cases']
    assert '2026-12-18' not in json.dumps(result)


def test_first_board_pairing_and_0935_ask(data):
    _close('2026-12-17')
    day = '2026-12-18'
    _write(paths.DAILY/day/'auction.csv', 'code,name,pct\nsh600000,甲,1\nsh600001,乙,2\n')
    _write(paths.DAILY/day/'midday.csv', 'code,name,pct\nsh600001,乙,-1\n')
    row = dict(quote_at='20261218093503', collected_at=day+'T09:35:10+08:00', issues=[],
               price=11, preclose=10, limit_up=11, ask=0, ask_volume=0)
    minute = data/'minute'/day
    _write(minute/'slots/0935.json', dict(day=day, minute='09:35', source='腾讯', rows={
        'sh600000': row, 'sh600001': dict(row, quote_at='20261218093459')}))
    _write(minute/'radar/0935.json', dict(day=day, minute='09:35', source='腾讯', rows={
        'sh600001': dict(row, price=10.2, ask=10.21, ask_volume=2)}))
    out = evo_market.analyze('2026-12-20')
    assert out['day'] == '2026-12-17' and out['intraday_day'] == day
    plain, resealed = out['first_board']
    assert plain['capped'] == 1 and plain['delta_pp'] is None and plain['paired'] == 0
    assert resealed['asks'] == 1 and resealed['delta_pp'] == -3
    assert out['coverage']['2026-12-17']['unknown'] == 2
    json.dumps(out, allow_nan=False)


def test_missed_contrast_and_incomplete_list(data):
    prev = _close('2026-12-16')
    _close('2026-12-17', (-4, 2, 7, -3))
    out = evo_market.analyze('2026-12-17')
    assert out['similar'] == ['2026-12-16']
    assert any(c['kind'] == '遗漏' and '丙' in c['title'] for c in out['cases'])
    assert {c['title'].split(' · ')[1][0] for c in out['cases'] if c['kind'] == '失败'} == {'甲', '丁'}
    _write(prev/'picks.csv', 'code,name,close,list\nsh600000,甲,10,first\n')
    assert not any(c['kind'] == '遗漏' for c in evo_market.analyze('2026-12-17')['cases'])


def test_after_hours_overseas_and_late_receipts(data):
    day = '2026-12-17'
    _close(day)
    _write(data/'overseas/us.INX.csv', 'date,close\n2026-12-15,100\n2026-12-16,101\n2026-12-17,300\n')
    root = data/'research-evidence'/day/'notice'
    _write(root/'index.json', dict(day=day, announcements={'1': dict(day=day, title='测试公告', code='sh600000',
                                                                    secName='甲', pdf=dict(sha256='ab'))}))
    _write(root/'raw/pdf_receipts.json', [dict(id='1', sha256='ab', http=200, received='2026-12-18T03:00:00+08:00')])
    result = json.dumps(evo_market.analyze(day), ensure_ascii=False)
    assert '+1.00%' in result and '测试公告' not in result
    assert '测试公告' in json.dumps(evo_market.analyze('2026-12-18'), ensure_ascii=False)


def test_sealed_vs_unknown_and_validated_ai_response(data):
    day = '2026-12-17'
    _close(day)
    stock = dict(groups=['首板'], bar_ok=True, net=10, pm=5, industry='银行', current_industry=True)
    scan = dict(day=day, universe={'sh600000': stock, 'sh600001': stock}, lists_ok=True, gaps=[],
                candidates=[], industries=[dict(name='银行', detail='银行业依据')], flow_source='新浪')
    record = dict(day=day, target='2026-12-18', mode='seal', at=day+'T16:00:00+08:00',
                  scan=scan, companies={}, company_issue='')
    raw = json.dumps(record).encode()
    version = sha256(raw).hexdigest()
    folder = data/'scout'/day/version
    _write(folder/'scan.json', raw.decode())
    code = 'sh600000'
    packet = scout_archive.packet(dict(record, version=version), code)
    answer = dict(day=day, code=code, version=version, finding='研究', counter='反证', verify='待核',
                  quote='银行业依据', verdict='存疑')
    event = dict(day=day, code=code, version=version, started=day+'T17:00:00+08:00', ended=day+'T17:01:00+08:00',
                 role='study', status='已返回', model='test', packet=packet, answer=answer,
                 instruction=scout_archive.ROLES['study'] + scout_archive.FORMAT)
    raw = json.dumps(event).encode()
    (folder/f'event-{sha256(raw).hexdigest()}.json').write_bytes(raw)
    coverage = evo_market.analyze(day)['coverage'][day]
    assert coverage['studied'] == 1 and coverage['unstudied'] == 1 and coverage['unknown'] == 0
    _write(folder/'event-invalid.json', {})
    coverage = evo_market.analyze(day)['coverage'][day]
    assert coverage['unknown'] == 1 and coverage['unstudied'] == 0
