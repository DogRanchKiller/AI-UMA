import json
from datetime import datetime

import pandas as pd
import pytest

from ashare import automation, bars, daily, duel, paths, p0_forward as forward, p0_study as study


DAYS = list(forward.sessions(forward.FIRST,'2026-12-18'))
CODES = [f'sh60000{i}' for i in range(6)]


@pytest.fixture
def local(tmp_path,monkeypatch):
    for attr,path in [('DATA',tmp_path),('DAILY',tmp_path/'daily'),('BARS',tmp_path/'bars.csv.gz')]:
        monkeypatch.setattr(paths,attr,path)
    root = tmp_path/'p0-forward'
    root.mkdir()
    duel._freeze(root/'registration.json',dict(spec=forward.SPEC,version=forward.version(),at=DAYS[0]+'T09:14+08:00'))
    picks = pd.DataFrame(dict(code=CODES,list=['first','first','ladder','ladder','ladder','pullback'],
                              boards=[1,1,3,2,3,0],industry='甲',amount=10000))
    frames = []
    for i,d in enumerate(DAYS):
        p = paths.day_dir(d)
        daily._write_csv(picks,p/'picks.csv')
        duel._freeze(p/'summary.json',dict(day=d,previous_day=DAYS[i-1],zt=5))
        m = pd.DataFrame(dict(code=CODES,trade_date=d,name='测试',open=10.,close=10.,low=9.5,high=11.,
                              amount=10000,volume=10,preclose=10.,adj=1.))
        if i==1:
            m.loc[[0,2],'open'] = 11.
            raw = pd.DataFrame(dict(code=CODES[:2],amount=[300,200],close=[11.,10.],pct=[10.,0.]))
            daily._write_csv(raw,p/'auction.csv')
            daily._write_csv(raw.assign(list='first',ratio=[.03,.02]),p/'auction_picks.csv')
            q = pd.DataFrame(dict(day=d,code=CODES[:2],minute='09:31',quote_at=d.replace('-','')+'093103',
                collected_at=d+'T09:31:05+08:00',issues='',error='',ask=[10.5,10.],ask_volume=10,limit_up=11.,preclose=10.))
            daily._write_csv(q,tmp_path/'minute'/d/'detail.csv')
        if i==2:
            m.loc[[0,3,5],'close'] = 10.5
            m.loc[4,'close'] = 10.2
        daily._write_csv(m,p/'market.csv')
        frames.append(m.assign(date=d))
    bars.save(pd.concat(frames))
    return root


def seal(day):
    now = datetime.fromisoformat(day+'T18:00+08:00')
    ok,detail = forward.check(day,update=True,now=now)
    assert ok,detail
    assert forward.check(day,now=now)[0]


def test_locked_open_can_trade_later_same_industry_ties_and_fees(local):
    for d in DAYS[:3]:
        seal(d)
    data = duel._read(local/'results'/f'{DAYS[2]}.json')
    r = {row['group']:row for row in data['rows']}
    assert data['coverage'][0]['quotes']==2
    assert r['竞价金额']['net']==pytest.approx(-.003)
    assert r['竞价高开']['diff']==pytest.approx(0)
    assert r['提前限价']['fill']==1 and r['提前限价']['other_fill']==.5
    # 10.49 买入后次日最低 9.50，触及 -7% 止损，不能按 10.50 收盘价结算。
    assert r['提前限价']['net']==pytest.approx((-.073-.003)/2)
    assert r['回落3%']['net']==pytest.approx(10.25/9.7-1-.003)
    assert r['同行最高板']['stress']==pytest.approx(.007)
    assert r['同行仅成交']['diff']==pytest.approx(-.03)
    assert r['回调与上涨占比']['net']==0 and r['回调与上涨占比']['stress_diff']==pytest.approx(-.044)
    assert not duel._read(local/'results'/f'{DAYS[1]}.json')['rows']
    seal(DAYS[3])
    assert forward.check(DAYS[2],now=datetime.fromisoformat(DAYS[3]+'T20:00+08:00'))[0]


def test_gap_cannot_shift_entry_or_stop_new_dates(local):
    seal(DAYS[0])
    late = datetime.fromisoformat(DAYS[2]+'T09:15+08:00')
    assert '禁止事后补录' in forward.check(DAYS[1],update=True,now=late)[1]
    assert not (local/f'{DAYS[1]}.json').exists()
    for d in DAYS[2:]:
        seal(d)
    data = duel._read(local/'results'/f'{DAYS[-1]}.json')
    assert data['gaps']=={DAYS[1]:'缺封存'}
    assert data['coverage'][0]['missing_next']==6
    assert {r['day'] for r in data['rows']}=={DAYS[2]}
    assert not any(r['group'].startswith('竞价') for r in data['rows'])


def test_no_retroactive_quote_or_replacement(local):
    seal(DAYS[0])
    file = paths.DATA/'minute'/DAYS[1]/'detail.csv'
    raw = pd.read_csv(file)
    bad = raw.copy()
    bad.loc[0,'ask_volume'] = 0
    bad.loc[1,'quote_at'] = 20261215093059
    daily._write_csv(bad,file)
    seal(DAYS[1])
    daily._write_csv(raw,file)
    seal(DAYS[2])
    data = duel._read(local/'results'/f'{DAYS[2]}.json')
    assert data['coverage'][0]['quotes']==0 and not data['gaps']
    f = local/f'{DAYS[2]}.json'
    f.write_text(json.dumps(dict(duel._read(f),up=99)),encoding='utf8')
    assert not forward.check(DAYS[2],update=True,now=datetime.fromisoformat(DAYS[2]+'T19:00+08:00'))[0]
    assert duel._read(f)['up']==99


def test_training_excludes_trades_settled_in_validation_year():
    dates = pd.bdate_range('2021-01-01',periods=61).strftime('%Y-%m-%d').tolist()+['2022-01-04']
    d = pd.DataFrame(0.,index=dates,columns=study.METHODS+['cash','open_fill','cap_fill','dip_fill','cash_fill'])
    d['known_year'] = [2021]*60+[2022,2022]
    d['dip_d2'] = .001
    d.loc[dates[-2],'open_rule'] = .5
    x = study.walk(d,{'情绪':pd.Series('一般',index=dates)})
    assert x.iloc[0].training==60 and x.iloc[0].choice=='dip_d2'


def test_report_only_reads_nightly_audit_seals_once(local,monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return cls.fromisoformat(DAYS[0]+'T21:40+08:00')

    monkeypatch.setattr(forward,'datetime',Clock)
    monkeypatch.setattr(paths,'REPORTS',local.parent/'reports')
    monkeypatch.setattr(paths,'LOG',local.parent/'run.log')
    monkeypatch.setattr(daily,'INFO',local.parent/'info.csv')
    daily._write_text('{}',paths.DATA/'research'/'model-lab'/'latest.json')
    monkeypatch.setattr(automation,'_call',lambda *args:pytest.fail(f'意外调用其他任务：{args}'))
    monkeypatch.setattr(automation,'_ready',lambda d:True)
    def inspect(day):
        ok,detail = forward.check(day)
        return {'短线三项前向':dict(ok=ok,detail=detail)}
    monkeypatch.setattr(automation,'inspect_day',inspect)
    file = local/f'{DAYS[0]}.json'
    assert automation._audit(DAYS[0],False)==['短线三项前向'] and not file.exists()
    assert automation._audit(DAYS[0],True)==[]
    assert duel._read(file)['at']==DAYS[0]+'T21:40:00+08:00'
    assert '首日无前向名单' in (paths.REPORTS/'自动运行.md').read_text(encoding='utf8')
