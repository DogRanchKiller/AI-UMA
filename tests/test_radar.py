import csv
import json
from datetime import timedelta

import pandas as pd
import pytest

from ashare import bars, exchange_calendar, minute, paths, radar
from test_minute import A, B, C, DAY, archive, at, quote
from test_sources import qq


def seed():
    (paths.DATA/'info.csv').write_text(f'code,name\n{A},甲\n{B},乙\n{C},ST丙\nsh688001,丁\n', encoding='utf8')
    rows = []
    d = DAY
    while len(rows) < 60:
        d -= timedelta(days=1)
        if exchange_calendar.is_session(d):
            for code in [A,B]:
                rows.append([str(d),code,10,10.1,9.9,10,10,100,100000,1])
    # 盘后落地的同日最高价不能参与当日轮巡。
    rows.append([str(DAY),B,10,11,10,10.9,10,250,260000,1])
    bars.save(pd.DataFrame(rows, columns=bars.COLS), paths.DATA/'bars.csv.gz')


def test_capture_rotation_replay_and_first_outcome(archive, qq):
    seed()
    for hm, price in [('09:30',10.2), ('09:31',10.3), ('09:32',10), ('09:34',10.3)]:
        qq[0].extend([(200, quote(A, hm, preclose=10)), (200, quote(B, hm, name='乙', price=price, vol=160, preclose=10))])
        minute.capture(clock=lambda: at(hm))
        assert '已留档' in minute.capture(clock=lambda: at(hm))
    assert qq[1] == [[A],[B]] * 4
    assert list(json.loads((archive/'slots/0930.json').read_bytes())['rows']) == [A]
    plan = json.loads((archive/'plan.json').read_bytes())
    base = json.loads((archive/'radar-base.json').read_bytes())
    data = json.loads((archive/'radar.json').read_bytes())
    assert data == radar.replay(archive, plan, base, minute.SLOTS[:5])
    assert data['missing'] == ['09:33 固定','09:33 轮巡']
    s = data['stocks'][B]
    assert s['outside'] and s['valid'] == 4 and s['expected'] == 5
    # 前期收盘都为 10，涨到 10.2 时均线分别为 10.04、10.02、10.01，同时触发中继。
    assert [(e['at'],e['on'],e['off']) for e in s['events']] == [
        ('09:30:08',[4,7],[]), ('09:32:08',[],[4,7]), ('09:34:08',[4,7],[])]
    assert s['checks'][6] and s['missed'] == ['09:33']
    assert [r['valid'] for r in data['rounds']] == [1,1,1,0,1]
    lost = radar.replay(archive, plan, base, minute.SLOTS[:4])['stocks'][B]
    assert lost['lastValid'] == '09:32:08' and lost['at'] == '09:33' and lost['delay'] == 7 and lost['age'] == 1
    assert lost['checks'] is None
    assert '前高 10.10' in s['basis'] and '午间资金待核' in s['basis']
    assert '固定名单外' in (paths.REPORTS/'盘中跟踪.html').read_text('utf8')
    assert minute.check()['expected'] == 242
    with (archive.parent/'radar-events.csv').open(encoding='utf-8-sig') as f:
        records = list(csv.DictReader(f))
    assert [r['kind'] for r in records] == ['放量突破平台','趋势中继']
    assert all(r['minute']=='09:30' and r['status_1']=='未到期' for r in records)


def test_wrong_day_duplicate_gap_and_stale_quote_break_evidence(archive, qq):
    seed()
    for hm in minute.SLOTS[:6]:
        text = quote(B,hm,price=10.2,preclose=10,vol=160)
        qq[0].extend([(200,quote(A,hm)),(200,text*2 if hm=='09:31' else text)])
        minute.capture(clock=lambda: at(hm))
    plan = json.loads((archive/'plan.json').read_bytes())
    base = json.loads((archive/'radar-base.json').read_bytes())
    with pytest.raises(ValueError):
        radar.replay(archive,plan,{**base,'day':'2026-12-10'},minute.SLOTS[:1])
    for hm in ['0932','0933','0934']:
        file = archive/'radar'/f'{hm}.json'
        slot = json.loads(file.read_bytes())
        if hm=='0932':
            slot['day']='2026-12-10'
        elif hm=='0933':
            slot['rows'][B]['quote_at']='20261210093308'
        else:
            slot['rows'][B]['quote_at']='20261211093459'
        radar._save(slot,file)
    result = radar.replay(archive,plan,base,minute.SLOTS[:6])
    assert result['issues']['报价或接收时间不符'] == 2 and result['issues']['回包重码'] == 1
    assert result['missing']==['09:32 轮巡']
    assert [e['label'] for e in result['stocks'][B]['events']] == ['首次观察','缺数中断','重新观察']


def test_no_future_funds_or_cross_lunch_transition(archive, qq):
    seed()
    for hm in ['11:30','13:00','13:01']:
        qq[0].extend([(200,quote(A,hm,preclose=10)),(200,quote(B,hm,preclose=10))])
        minute.capture(clock=lambda: at(hm))
    plan = json.loads((archive/'plan.json').read_bytes())
    base = json.loads((archive/'radar-base.json').read_bytes())
    radar._save(dict(day=str(DAY),available='13:00:10',source='新浪',nets={B:100}),archive/'radar-noon.json')
    for end in [121,122]:
        s = radar.replay(archive,plan,base,minute.SLOTS[:end])['stocks'][B]
        assert not s['events'] and s['checks'][2] is None
    s = radar.replay(archive,plan,base,minute.SLOTS[:123])['stocks'][B]
    assert s['events'][0]['on']==[2] and s['events'][0]['at']=='13:01:08'


def test_price_clues_and_flow_sources():
    b = dict(last=10, five=[10.6,10.5,10.4,10.3,10], start=9, sum9=90, sum19=180,
             earlier=9, high=10.8, low=9.8, avg=100, net=-100, leader=['银行',2])
    q = dict(price=10.3, preclose=10, low=9.95, volume=80, limit_up=11)
    funds = dict(source='东财',nets={B:100})
    checks, _, _ = radar.conditions(b,q,funds,B)
    assert checks[3] and checks[5] and not checks[6]
    assert radar.conditions(b,q,{**funds,'source':'新浪'},B)[0][3] is None
    sealed = dict(q,price=11,ask=0,ask_volume=0,volume=180)
    assert radar.conditions(b,sealed,funds,B)[0][0] is True
    assert radar.conditions(b,dict(q,price=11),funds,B)[0][0] is None


def test_partial_turn_after_lunch_cannot_reuse_morning_hit(archive, qq):
    seed()
    qq[0].extend([(200,quote(A,'11:30')), (200,quote(B,'11:30',price=10.2,preclose=10,vol=160))])
    minute.capture(clock=lambda: at('11:30'))
    plan = json.loads((archive/'plan.json').read_bytes())
    base = json.loads((archive/'radar-base.json').read_bytes())
    base['names'][C] = '丙'
    base['groups'].append([C])
    data = radar.replay(archive,plan,base,minute.SLOTS[:122])
    assert data['rounds'] == [dict(start='11:30',end='13:00',batches=2,valid=1,expected=2)]
    s = data['stocks'][B]
    assert s['lastValid']=='11:30:08' and s['age']==1 and s['checks'] is None
    assert s['events'][0]['on']==[4,7] and data['stocks'][C]['missed']==['13:00']


def test_review_old_fixed_only_day_preserves_cutoff(archive, qq):
    seed()
    radar._save(dict(day=str(DAY),through='11:30',reconstructed=True,stocks={A:dict(name='甲'),B:dict(name='乙')}),
                archive/'radar.json')
    minute.check()
    data = json.loads((archive/'radar.json').read_bytes())
    assert data['uncovered'] == 121 and data['through'] == '11:30' and data['reconstructed']
    assert data['stocks'][A]['expected'] == 121 and data['stocks'][B]['expected'] == 0
    assert not data['rounds'] and not (archive/'radar-base.json').exists() and not qq[1]
